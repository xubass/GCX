using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

partial class Shell
{
    const int ShowGcx = 0x8000 + 0x47;
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern bool SetProp(IntPtr hwnd, string name, IntPtr value);
    NotifyIcon tray;
    TrayMenu trayMenu;
    string lastTrayStyle;
    string TrayStyleFile { get { return Path.Combine(profile, "gcx-tray.txt"); } }
    string WindowSettingsFile { get { return Path.Combine(profile, "gcx-window.json"); } }
    WindowSettings options;
    bool waitingForOpen, restoring;
    FormWindowState restoreState = FormWindowState.Normal;

    // Sign-in runs before WebView2. Keep the four window choices in the
    // per-user profile and use the actual Windows shortcut for the fifth.
    sealed class WindowSettings
    {
        public bool hideOnStartup = true;
        public bool minimizeToTray = false;
        public bool keepRunning = true;
        public bool showTrayIcon = true;

        public void Set(string key, bool value)
        {
            switch (key)
            {
                case "hideOnStartup": hideOnStartup = value; break;
                case "minimizeToTray": minimizeToTray = value; break;
                case "keepRunning": keepRunning = value; break;
                case "showTrayIcon": showTrayIcon = value; break;
                default: throw new ArgumentException("Unknown window setting.");
            }
        }
    }

    WindowSettings ReadWindowSettings()
    {
        try
        {
            var file = new FileInfo(WindowSettingsFile);
            if (file.Exists && file.Length <= 2048)
            {
                var saved = json.Deserialize<Dictionary<string,object>>(File.ReadAllText(file.FullName));
                var result = new WindowSettings();
                if (saved != null)
                    foreach (var item in saved)
                        if (item.Value is bool) result.Set(item.Key, (bool)item.Value);
                return result;
            }
        }
        catch (IOException) {}
        catch (UnauthorizedAccessException) {}
        catch (ArgumentException) {}
        catch (InvalidOperationException) {}
        return new WindowSettings();
    }

    void SaveWindowSetting(string key, bool value)
    {
        var next = ReadWindowSettings();
        next.Set(key, value);
        Directory.CreateDirectory(profile);
        string file = WindowSettingsFile, temp = file + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllText(temp, json.Serialize(next));
            if (File.Exists(file)) File.Replace(temp, file, null);
            else File.Move(temp, file);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
        options = next;
        tray.Visible = options.showTrayIcon;
    }

    void InitTray(bool background)
    {
        options = ReadWindowSettings();
        trayMenu = new TrayMenu((s,e) => RestoreWindow(), (s,e) => RequestExit());
        ReadTrayStyle();
        tray = new NotifyIcon { Icon=Icon, ContextMenuStrip=trayMenu };
        UpdateTrayLabel();
        tray.MouseClick += (s,e) => { if (e.Button == MouseButtons.Left) RestoreWindow(); };
        tray.MouseDoubleClick += (s,e) => { if (e.Button == MouseButtons.Left) RestoreWindow(); };
        tray.Visible = options.showTrayIcon;
        // Only the sign-in shortcut requests background startup. Opening the
        // pinned or desktop launcher must always be able to recover the form.
        waitingForOpen = background && options.hideOnStartup;
        Resize += (s,e) => {
            if (!Visible || quitting || waitingForOpen || restoring) return;
            if (WindowState != FormWindowState.Minimized) restoreState = WindowState;
            else if (options.minimizeToTray && tray.Visible) Hide();
        };
    }

    // Cache only the validated colors and language so login can stay windowless.
    void ReadTrayStyle()
    {
        try
        {
            var file = new FileInfo(TrayStyleFile);
            if (!file.Exists || file.Length > 80) return;
            string saved = File.ReadAllText(file.FullName);
            string[] parts = saved.Split('|');
            if (parts.Length == 2 && (parts[0] == "en" || parts[0] == "zh-CN") &&
                trayMenu.Appearance(parts[0] == "en", parts[1])) lastTrayStyle = saved;
        }
        catch (IOException) {}
        catch (UnauthorizedAccessException) {}
    }

    void SyncTrayStyle(Dictionary<string,object> args)
    {
        object locale, colors;
        if (!args.TryGetValue("language", out locale)) return;
        bool en = (locale as string) == "en";
        string palette = args.TryGetValue("trayColors", out colors) ? colors as string : TrayMenu.Graphite;
        string style = (en ? "en|" : "zh-CN|") + palette;
        if (style == lastTrayStyle || !trayMenu.Appearance(en, palette)) return;
        lastTrayStyle = style;
        try { File.WriteAllText(TrayStyleFile,style); }
        catch (IOException) {}
        catch (UnauthorizedAccessException) {}
    }

    void UpdateTrayLabel()
    {
        if (tray != null) tray.Text = Text.Length > 63 ? Text.Substring(0, 60) + "…" : Text;
    }

    // Start only the notification icon and the native message loop at sign-in.
    // Shown starts WebView2 and the normal connection flow on first open.
    protected override void SetVisibleCore(bool value)
    {
        if (value && waitingForOpen)
        {
            if (!IsHandleCreated) CreateHandle();
            return;
        }
        base.SetVisibleCore(value);
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == ShowGcx)
        {
            if (!quitting) BeginInvoke((Action)RestoreWindow);
            return;
        }
        base.WndProc(ref m);
    }

    void RestoreWindow()
    {
        if (quitting || IsDisposed) return;
        waitingForOpen = false;
        // WinForms can report a second minimized Resize while showing a
        // previously hidden iconic window. Restore only once it is visible.
        restoring = true;
        try
        {
            if (!Visible) Show();
            if (WindowState == FormWindowState.Minimized) WindowState = restoreState;
        }
        finally { restoring = false; }
        Activate();
        if (connected && !picking) web.Focus();
    }

    void RequestExit()
    {
        if (quitting || picking) return;
        if (connected)
        {
            // The page owns unsent drafts. Only the controller can accept exit
            // after checking all active jobs and releasing the project locks.
            web.CoreWebView2.PostWebMessageAsJson("{\"type\":\"closeRequest\"}");
            return;
        }
        quitting = true;
        Close();
    }

    void StartupSetting(Dictionary<string,object> args)
    {
        bool enabled = false, failed = false;
        bool? requested = null;
        string failedKey = null;
        object field, value;
        string key = args.TryGetValue("key", out field) ? field as string : "startup";
        if (args.TryGetValue("enabled", out value))
        {
            try
            {
                if (!(value is bool)) throw new ArgumentException();
                if (key == "startup") requested = (bool)value;
                else SaveWindowSetting(key, (bool)value);
            }
            catch (Exception) { failedKey = key ?? "unknown"; }
        }
        // A missing or unrelated Startup shortcut must not disable the other
        // controls or let a window preference rewrite that shortcut.
        try
        {
            string release = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, @"..\.."));
            string launcher = Path.GetFullPath(Path.Combine(release, @"..\..\GCX.exe"));
            if (!File.Exists(Path.Combine(release, "release.json")) || !File.Exists(launcher))
                throw new IOException("GCX is not installed.");
            enabled = Links.Startup(launcher, requested);
            failed = requested.HasValue && requested.Value != enabled;
        }
        catch (Exception) { failed = true; }
        web.CoreWebView2.PostWebMessageAsJson(json.Serialize(new { type="startup", enabled, failed, options, failedKey }));
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing && tray != null)
        {
            tray.Visible = false;
            tray.Dispose();
            trayMenu.Dispose();
            tray = null;
        }
        base.Dispose(disposing);
    }
}
