// Compiled into a test-only WebView host. Never touches the user's Startup folder.
#if !TRIAL
#error TrayChecks requires an isolated installation.
#endif
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

// Read the real property stores, independently of the process AppID. A process
// can inherit the launcher's package identity even when its own ID was set.
static partial class Links
{
    [DllImport("ole32.dll")]
    static extern int PropVariantClear(ref Value value);

    static string ReadAppId(IPropertyStore store)
    {
        var key = new Key {format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), id = 5};
        Value value;
        store.GetValue(ref key, out value);
        try { return value.type == (ushort)VarEnum.VT_LPWSTR ? Marshal.PtrToStringUni(value.text) : null; }
        finally { PropVariantClear(ref value); }
    }

    internal static string WindowId(IntPtr window)
    {
        var iid = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        SHGetPropertyStoreForWindow(window, ref iid, out store);
        try { return ReadAppId(store); }
        finally { Marshal.ReleaseComObject(store); }
    }

    internal static string ShortcutId(string file)
    {
        IShellLink link = (IShellLink)new Shortcut();
        try
        {
            ((System.Runtime.InteropServices.ComTypes.IPersistFile)link).Load(file, 0);
            return ReadAppId((IPropertyStore)link);
        }
        finally { Marshal.FinalReleaseComObject(link); }
    }
}

partial class Shell
{
    [DllImport("user32.dll")]
    static extern IntPtr SendMessage(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam);

    static void Expect(bool value, string check)
    {
        if (!value) throw new InvalidOperationException("Tray check failed: " + check);
    }

    static async Task WaitUntil(Func<bool> done, string check)
    {
        for (int i=0; i<150; i++)
        {
            if (done()) return;
            await Task.Delay(80);
        }
        throw new TimeoutException(check);
    }

    async Task SetOption(string name, bool value)
    {
        string expected=value ? "true" : "false";
        var core=web.CoreWebView2;
        await core.ExecuteScriptAsync("window.currentStartup=null;window.chrome.webview.postMessage({cmd:'startup',key:'"+
            name+"',enabled:"+expected+"})");
        for(int i=0;i<60;i++)
        {
            if(await core.ExecuteScriptAsync("window.currentStartup?.options."+name)==expected)
            {
                Expect(await core.ExecuteScriptAsync("window.currentStartup.enabled && !window.currentStartup.failedKey")=="true",
                    "startup shortcut unaffected by "+name);
                return;
            }
            await Task.Delay(50);
        }
        throw new TimeoutException("Missing window setting reply: "+name);
    }

    async void Exercise(string launcher, string startup, string mode)
    {
        try
        {
            await Task.Delay(150);
            string root = Environment.GetEnvironmentVariable("GCX_TRIAL");
            string pin = Links.ShortcutId(Path.Combine(root, @"Desktop\GCX.lnk"));
            Expect(pin=="GCX.Desktop" && pin==Links.ShortcutId(Path.Combine(root, @"Menu\GCX.lnk")),
                "desktop and Start menu use the stable pinned identity");
            Expect(IsHandleCreated && Links.WindowId(Handle)==pin, "window identity at sign-in");
            if (mode=="visible-login")
            {
                await WaitUntil(()=>Visible && connected, "visible sign-in");
                Expect(!options.hideOnStartup && options.minimizeToTray && !options.keepRunning &&
                    !options.showTrayIcon && !tray.Visible, "all window choices survive restart");
                await WaitUntil(()=>File.Exists(startup), "visible login shortcut");
                await web.CoreWebView2.ExecuteScriptAsync("window.chrome.webview.postMessage({cmd:'startup',enabled:false})");
                await WaitUntil(()=>!File.Exists(startup), "disabled sign-in on second run");
                Console.WriteLine("PASS saved window settings on sign-in");
                Console.Out.Flush();
                return;
            }
            Expect(!Visible && !connected && tray.Visible && IsHandleCreated, "hidden form and tray at login");
            var area = Screen.FromPoint(Cursor.Position).WorkingArea;
            trayMenu.Show(new System.Drawing.Point(area.Right-12,area.Bottom-12), ToolStripDropDownDirection.AboveLeft);
            await Task.Delay(120);
            Expect(trayMenu.Visible && !Visible && !connected, "menu without WebView or main window");
            Expect(area.Contains(trayMenu.Bounds) && trayMenu.Region != null &&
                   trayMenu.ClientRectangle.Contains(trayMenu.OpenAction.Bounds) &&
                   trayMenu.ClientRectangle.Contains(trayMenu.QuitAction.Bounds), "menu fits onscreen");
            Expect(!trayMenu.ShowImageMargin && trayMenu.OpenAction.Text=="打开 GCX", "first launch defaults");
            trayMenu.Close();
            if (mode=="exit-early")
            {
                RecreateHandle();
                Expect(!Visible && !connected && Links.WindowId(Handle)==pin, "identity on recreated hidden handle");
                trayMenu.QuitAction.PerformClick();
                return;
            }
            Expect(!Links.Startup(launcher, null), "startup disabled");
            Expect(Links.Startup(launcher, true) && File.Exists(startup), "opt-in");
            Expect(!Links.Startup(launcher, false) && !File.Exists(startup), "opt-out");
            Links.Update(Path.GetDirectoryName(startup), "GCX", launcher, "--other", false);
            try { Links.Startup(launcher, false); throw new InvalidOperationException("foreign link"); }
            catch (IOException) { Expect(File.Exists(startup), "foreign link preserved"); }
            File.Delete(startup);
            using (var app = Process.Start(launcher, "--tray"))
            {
                Expect(app.WaitForExit(5000) && app.ExitCode==0, "second startup");
                await Task.Delay(300);
                Expect(!Visible, "sign-in doesn't restore an existing window");
            }
            using (var app = Process.Start(launcher))
                Expect(app.WaitForExit(5000) && app.ExitCode==0, "activate launcher");
            await WaitUntil(()=>Visible && connected, "no activation or ready handshake");
            Expect(Links.WindowId(Handle)==pin, "window identity after activation");
            var core = web.CoreWebView2;
            await WaitUntil(()=>File.Exists(startup), "WebView toggle on");
            Expect(Links.Startup(launcher, null), "tray link with correct arguments");
            Expect(trayMenu.QuitAction.Text=="Quit GCX", "localized menu");
            Expect(File.ReadAllText(TrayStyleFile)=="en|"+TrayMenu.Graphite, "cache before next sign-in");
            string colors = TrayMenu.Graphite.Replace("#222222","#1b302a");
            await core.ExecuteScriptAsync("window.chrome.webview.postMessage({cmd:'theme',language:'zh-CN',trayColors:'"+colors+"'})");
            await WaitUntil(()=>trayMenu.QuitAction.Text=="退出 GCX", "live language update");
            Expect(trayMenu.BackColor.R==0x1b, "live theme update");
            trayMenu.Appearance(true,TrayMenu.Graphite);
            ReadTrayStyle();
            Expect(trayMenu.BackColor.R==0x1b && trayMenu.QuitAction.Text=="退出 GCX", "cached sign-in appearance");
            // Use the actual title-bar commands. An external WM_CLOSE is
            // reported as TaskManagerClosing by WinForms, unlike SC_CLOSE.
            SendMessage(Handle, 0x112, (IntPtr)0xf060, IntPtr.Zero);
            await Task.Delay(300);
            Expect(!Visible && !quitting && tray.Visible && connected, "X keeps WebView");
            trayMenu.OpenAction.PerformClick();
            await Task.Delay(200);
            Expect(Visible && core == web.CoreWebView2, "restore original WebView");
            SendMessage(Handle, 0x112, (IntPtr)0xf020, IntPtr.Zero);
            await Task.Delay(200);
            Expect(Visible && ShowInTaskbar && WindowState==FormWindowState.Minimized && tray.Visible,
                "default minimize keeps taskbar button");
            Expect(Links.WindowId(Handle)==pin, "minimized window belongs to the pinned GCX button");
            using (var app = Process.Start(launcher))
                Expect(app.WaitForExit(5000) && app.ExitCode==0, "reopen after minimize");
            await WaitUntil(()=>Visible && WindowState!=FormWindowState.Minimized, "restore after minimize");
            await SetOption("minimizeToTray",true);
            WindowState = FormWindowState.Maximized;
            await Task.Delay(100);
            WindowState = FormWindowState.Minimized;
            await WaitUntil(()=>!Visible, "minimize from maximized");
            trayMenu.OpenAction.PerformClick();
            await WaitUntil(()=>Visible && WindowState==FormWindowState.Maximized, "restore maximized");
            Expect(Links.WindowId(Handle)==pin, "identity after restoring from tray");
            Expect(await core.ExecuteScriptAsync("document.querySelector('input').value")=="\"draft-123\"", "retained draft");
            Close();
            trayMenu.QuitAction.PerformClick();
            await WaitUntil(()=>Visible, "hidden exit requested confirmation");
            Expect(!quitting, "page gate preserved");
            await SetOption("showTrayIcon",false);
            Expect(!tray.Visible && Visible, "hide tray icon immediately");
            WindowState=FormWindowState.Minimized;
            await Task.Delay(150);
            Expect(Visible && ShowInTaskbar, "never minimize to an absent tray icon");
            RestoreWindow();
            SendMessage(Handle, 0x112, (IntPtr)0xf060, IntPtr.Zero);
            Expect(!Visible && !quitting, "close keeps background without icon");
            using (var app = Process.Start(launcher))
                Expect(app.WaitForExit(5000) && app.ExitCode==0, "launcher with no tray icon");
            await WaitUntil(()=>Visible && connected, "recover via pinned shortcut");
            await SetOption("showTrayIcon",true);
            Expect(tray.Visible,"show tray icon immediately");
            await SetOption("keepRunning",false);
            await core.ExecuteScriptAsync("window.exitRequested=false");
            SendMessage(Handle, 0x112, (IntPtr)0xf060, IntPtr.Zero);
            await Task.Delay(300);
            Expect(Visible && !quitting && await core.ExecuteScriptAsync("window.exitRequested")=="true",
                "close with background disabled uses draft gate");
            await SetOption("hideOnStartup",false);
            await SetOption("showTrayIcon",false);
            string saved=File.ReadAllText(WindowSettingsFile);
            await core.ExecuteScriptAsync("window.chrome.webview.postMessage({cmd:'startup',key:'unknown',enabled:false})");
            await core.ExecuteScriptAsync("window.chrome.webview.postMessage({cmd:'startup',key:'showTrayIcon',enabled:'false'})");
            await Task.Delay(150);
            Expect(!tray.Visible && saved==File.ReadAllText(WindowSettingsFile) && Links.Startup(launcher,null),
                "ignore invalid keys and non-boolean values");
            await core.ExecuteScriptAsync("window.chrome.webview.postMessage({cmd:'startup',enabled:false})");
            await WaitUntil(()=>!File.Exists(startup), "WebView toggle off");
            Console.WriteLine("PASS native tray and startup");
            Console.Out.Flush();
            // A simulated backend sends !close on the original input pipe.
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex);
            Environment.ExitCode = 1;
            quitting = true;
            Close();
        }
    }

    internal static void TestMain(string[] args)
    {
        Console.SetIn(new StreamReader(Console.OpenStandardInput(),new UTF8Encoding(false)));
        Console.SetOut(new StreamWriter(Console.OpenStandardOutput(),new UTF8Encoding(false)){AutoFlush=true});
        string root=Environment.GetEnvironmentVariable("GCX_TRIAL");
        string launcher=Path.Combine(root, @"Programs\GCX\GCX.exe");
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch(EntryPointNotFoundException) {}
        Application.EnableVisualStyles();
        var form = new Shell(new string[] { Path.Combine(root,"offline"), Path.Combine(root,"test-profile"),root,"--tray" });
        int ticks = 0;
        using (var timer = new Timer {Interval=150})
        {
            timer.Tick += (o,e) => {
                if (ticks++ == 0) form.Exercise(launcher,Path.Combine(root,@"Startup\GCX.lnk"),args.Length==1 ? args[0] : "");
                if (ticks > 230) { Environment.ExitCode = 2; form.quitting=true; form.Close(); }
            };
            timer.Start();
            Application.Run(form);
        }
        Expect(form.IsDisposed && form.tray==null, "released tray");
    }
}

static class TrayChecks
{
    [STAThread]
    static void Main(string[] args) { Shell.TestMain(args); }
}
