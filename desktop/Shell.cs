// A local WebView2 window for GCX. The only backend transport is a pair of
// inherited, anonymous stdin/stdout pipes. The window never hosts a server.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

partial class Shell : Form
{
    const string Origin = "https://gcx.local/index.html";
    const string UploadRequest = "!allowUpload ";
    readonly WebView2 web = new WebView2();
    CoreWebView2Environment runtime;
    // Only the controller may retry a failed bootstrap, before any UI
    // command. A new host also gets a fresh STA and WebView2 environment.
    const int RetryStartup = 75;
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength=24*1024*1024 };
    readonly string ui, profile;
    string workspace;
    bool connected, quitting, picking, releasing, released;
    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
    [DllImport("user32.dll")]
    static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(uint process);
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string value);

    Shell(string[] args)
    {
        ui = Path.GetFullPath(args[0]);
        profile = Path.GetFullPath(args[1]);
        SetWorkspace(args[2]);
        BackColor = Color.FromArgb(18,18,18);
        Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        ShowIcon = true;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.None;
        var area = Screen.FromPoint(Cursor.Position).WorkingArea;
        using (var g = Graphics.FromHwnd(IntPtr.Zero))
        {
            double scale = g.DpiX / 96.0;
            MinimumSize = new Size(Math.Min(area.Width,(int)(704*scale)), Math.Min(area.Height,(int)(530*scale)));
            Size = new Size(Math.Min(area.Width-42,(int)(1170*scale)), Math.Min(area.Height-45,(int)(800*scale)));
        }
        web.DefaultBackgroundColor = BackColor;
        web.Dock = DockStyle.Fill;
        Controls.Add(web);
        Shown += Start;
        FormClosing += OnClosingRequest;
        InitTray(args.Length == 4);
    }
    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        Links.SetWindowAppId(Handle);
        SetProp(Handle, "GCX.Desktop.MainWindow", new IntPtr(1));
        ApplyTitleColor();
    }
    protected override void OnHandleDestroyed(EventArgs e)
    {
        if (IsHandleCreated) Links.SetWindowAppId(Handle, clear:true);
        base.OnHandleDestroyed(e);
    }
    void ApplyTitleColor()
    {
        int dark = BackColor.GetBrightness() < 0.5f ? 1 : 0;
        int color = ColorTranslator.ToWin32(BackColor);
        DwmSetWindowAttribute(Handle, 20, ref dark, 4);
        DwmSetWindowAttribute(Handle, 35, ref color, 4);
    }
    void SetFrame(string value)
    {
        int rgb;
        if (value == null || value.Length != 7 || value[0] != '#' ||
            !int.TryParse(value.Substring(1), System.Globalization.NumberStyles.AllowHexSpecifier,
                          System.Globalization.CultureInfo.InvariantCulture, out rgb)) return;
        BackColor = Color.FromArgb(rgb >> 16, (rgb >> 8) & 255, rgb & 255);
        web.DefaultBackgroundColor = BackColor;
        ApplyTitleColor();
    }
    void Output(object obj)
    {
        Console.WriteLine(json.Serialize(obj));
    }
    void OnClosingRequest(object sender, FormClosingEventArgs e)
    {
        if (released || e.CloseReason == CloseReason.WindowsShutDown) return;
        if (!quitting && e.CloseReason == CloseReason.UserClosing && tray != null)
        {
            if (options.keepRunning)
            {
                e.Cancel = true;
                Hide();
                return;
            }
            if (connected)
            {
                // Use the same draft prompt and active-job checks as Quit.
                e.Cancel = true;
                RequestExit();
                return;
            }
        }
        quitting = true;
        if (runtime==null) return;
        e.Cancel = true;
        if (releasing) return;
        releasing = true;
        // Leave the WebView2 callback before releasing its controller.
        BeginInvoke((Action)ReleaseAndClose);
    }
    async void ReleaseAndClose()
    {
        // The browser process can outlive the last control. Keep the STA
        // pumping until the profile is released. Another GCX window may
        // legitimately share this process, so never force it to terminate.
        var exited = new TaskCompletionSource<bool>();
        EventHandler<CoreWebView2BrowserProcessExitedEventArgs> onExit =
            (s,e) => exited.TrySetResult(true);
        bool listening = false;
        try
        {
            Hide();
            try { runtime.BrowserProcessExited += onExit; listening = true; }
            catch (Exception) { /* Older or disconnected runtimes. */ }
            web.Dispose();
            if (listening)
                await Task.WhenAny(exited.Task,Task.Delay(1500));
            Console.Error.WriteLine(exited.Task.IsCompleted ? "GCX_WEBVIEW_EXIT released" :
                listening ? "GCX_WEBVIEW_EXIT shared-or-pending" : "GCX_WEBVIEW_EXIT disposed");
        }
        catch (Exception ex) { Console.Error.WriteLine("GCX_WEBVIEW_EXIT 0x"+ex.HResult.ToString("X8")); }
        finally
        {
            if (listening)
            {
                try { runtime.BrowserProcessExited -= onExit; }
                catch (Exception) { /* The runtime has already exited. */ }
            }
            runtime = null;
            released = true;
            if (!IsDisposed) Close();
        }
    }
    internal static bool TransientStartup(Exception error)
    {
        for (var ex=error; ex!=null; ex=ex.InnerException)
        {
            // The COM error text has been observed with differing HRESULTs.
            if (ex.Message.IndexOf("Expecting object to be local",StringComparison.OrdinalIgnoreCase)>=0)
                return true;
            switch (unchecked((uint)ex.HResult))
            {
                case 0x80004004: // E_ABORT during environment/controller creation
                case 0x80010108: // RPC_E_DISCONNECTED
                case 0x800401FD: // CO_E_OBJNOTCONNECTED
                case 0x800706BA: // RPC server unavailable
                case 0x800706BE: // RPC call failed
                    return true;
            }
        }
        return false;
    }
    async void Start(object sender, EventArgs e)
    {
        string stage = "environment";
        try
        {
            runtime = await CoreWebView2Environment.CreateAsync(null,profile,null);
            if (quitting || IsDisposed) return;
            stage = "controller";
            await web.EnsureCoreWebView2Async(runtime);
            if (quitting || IsDisposed) return;
            stage = "settings";
            var core = web.CoreWebView2;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsZoomControlEnabled = true;
            core.Settings.AreDefaultScriptDialogsEnabled = false;
            web.AllowExternalDrop = false;
            core.SetVirtualHostNameToFolderMapping("gcx.local",ui,CoreWebView2HostResourceAccessKind.Deny);
            core.NavigationStarting += (s,n) => { if (n.Uri != Origin) n.Cancel = true; };
            core.NewWindowRequested += (s,n) => { n.Handled = true; };
            core.PermissionRequested += (s,n) => { n.State = CoreWebView2PermissionState.Deny; };
            core.DownloadStarting += (s,n) => { n.Cancel = true; };
            core.WebMessageReceived += Received;
            core.NavigationCompleted += (s,n) => {
                if (quitting) return;
                if (!n.IsSuccess && !connected) Fatal("Could not open the local GCX interface. " + n.WebErrorStatus);
                else web.Focus();
            };
            core.ProcessFailed += (s,n) => {
                if (!quitting && n.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                    Fatal("The WebView2 renderer stopped. Please reopen GCX.");
            };
            stage = "navigate";
            new Thread(ReadPipe){IsBackground=true}.Start();
            core.Navigate(Origin);
        }
        catch(Exception ex)
        {
            if (quitting || IsDisposed) return;
            if (stage=="environment" && ex.GetBaseException() is WebView2RuntimeNotFoundException)
            {
                Fatal("WebView2 Runtime is missing.",76);
                return;
            }
            bool retry = !connected && TransientStartup(ex);
            Console.Error.WriteLine("GCX_WEBVIEW_START "+stage+" 0x"+ex.GetBaseException().HResult.ToString("X8"));
            Fatal(ex.Message,retry ? RetryStartup : 1);
        }
    }
    void Fatal(string message,int code=1)
    {
        if (quitting) return;
        Console.Error.WriteLine(message.Substring(0,Math.Min(600,message.Length)));
        Environment.ExitCode = code;
        quitting = true;
        Close();
    }
    void SetWorkspace(string path)
    {
        workspace = path;
        Text = "GCX  ·  " + new DirectoryInfo(path).Name;
        UpdateTrayLabel();
    }
    void Browse(bool chinese, bool storage)
    {
        try
        {
            string folder = FolderPicker.Open(Handle, chinese, storage ? profile : workspace,storage);
            if (!String.IsNullOrEmpty(folder))
                Output(new {cmd=storage ? "storagePicked" : "picked",path=folder});
        }
        catch (Exception ex)
        {
            web.CoreWebView2.PostWebMessageAsJson(json.Serialize(new {type="error", message=ex.Message}));
        }
        finally { picking = false; }
    }
    void SaveImage(string message)
    {
        if (picking) return;
        picking = true;
        string status;
        try { status = new ImageDownload(message).Save(dialog => dialog.ShowDialog(this)); }
        catch (Exception) { status = "failed"; }
        finally { picking = false; }
        if (!quitting && !IsDisposed)
            web.CoreWebView2.PostWebMessageAsJson(json.Serialize(new {type="imageSaveResult",status=status}));
    }
    void Received(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (e.Source != Origin || quitting) return;
        try
        {
            var args = json.Deserialize<Dictionary<string,object>>(e.WebMessageAsJson);
            var cmd = args["cmd"] as string;
            if (cmd == "ready" || cmd == "theme")
            {
                SyncTrayStyle(args);
                object frame;
                if (args.TryGetValue("frame", out frame)) SetFrame(frame as string);
                if (cmd == "theme") return;
                connected = true;
            }
            if (cmd == "startup") { StartupSetting(args); return; }
            if (cmd == "showWindow") { RestoreWindow(); return; }
            if (cmd == "browse" || cmd == "browseStorage")
            {
                if (picking) return;
                object language;
                bool chinese = args.TryGetValue("language", out language) && (string)language == "zh-CN";
                picking = true;
                // Let WebView2 finish its callback before entering the modal message loop.
                BeginInvoke((Action)(() => Browse(chinese,cmd=="browseStorage")));
                return;
            }
            if (cmd == "folder" || cmd == "picked" || cmd == "storagePicked") return; // Only the OS can supply a new path.
            Console.WriteLine(e.WebMessageAsJson);
        }
        catch(Exception ex)
        {
            web.CoreWebView2.PostWebMessageAsJson(json.Serialize(new {type="error", message=ex.Message}));
        }
    }
    void ReadPipe()
    {
        try
        {
            for(;;)
            {
                string line = Console.ReadLine();
                if (line == null || line == "!close") break;
                BeginInvoke((Action)(() => {
                    if (quitting || IsDisposed) return;
                    if (line == "!show") RestoreWindow();
                    else if (connected && line.StartsWith(UploadRequest, StringComparison.Ordinal))
                    {
                        // Only the controller pipe can name the upload worker. Never
                        // grant foreground rights to all processes or from the tray.
                        int pid;
                        if (GetForegroundWindow()==Handle && Int32.TryParse(line.Substring(UploadRequest.Length),out pid) && pid>0)
                            AllowSetForegroundWindow((uint)pid);
                    }
                    else if (line.StartsWith("!project "))
                        SetWorkspace(line.Substring(9));
                    else if (connected && line.StartsWith("!saveImage ",StringComparison.Ordinal))
                        SaveImage(line.Substring("!saveImage ".Length));
                    else if (connected)
                        web.CoreWebView2.PostWebMessageAsJson(line);
                }));
            }
            BeginInvoke((Action)(()=> {quitting=true;Close();}));
        }
        catch(InvalidOperationException) {}
    }
    [STAThread]
    static void Main(string[] args)
    {
        Console.SetIn(new StreamReader(Console.OpenStandardInput(),new UTF8Encoding(false)));
        Console.SetOut(new StreamWriter(Console.OpenStandardOutput(),new UTF8Encoding(false)){AutoFlush=true});
        Console.SetError(new StreamWriter(Console.OpenStandardError(),new UTF8Encoding(false)){AutoFlush=true});
        if (args.Length == 1 && args[0] == "--runtime-check")
        {
            try
            {
                string version = CoreWebView2Environment.GetAvailableBrowserVersionString();
                Environment.ExitCode = String.IsNullOrEmpty(version) ? 1 : 0;
            }
            catch (Exception) { Environment.ExitCode = 1; }
            return;
        }
        // A taskbar pin can target the running WebView host instead of its launcher.
        if (args.Length == 0)
        {
            string versionDir = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, @"..\.."));
            string launcher = Path.GetFullPath(Path.Combine(versionDir, @"..\..\GCX.exe"));
            if (File.Exists(Path.Combine(versionDir, "release.json")) && File.Exists(launcher))
                System.Diagnostics.Process.Start(launcher);
            return;
        }
        if (args.Length == 5 && args[0] == "--snapshot")
        {
            if (args[4]!="desktop" && args[4]!="mobile" && args[4]!="both")
            {
                Environment.ExitCode=1;
                return;
            }
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch(EntryPointNotFoundException) {}
            Application.EnableVisualStyles();
            Application.Run(new Snapshot(args[1],args[2],args[3],args[4]));
            return;
        }
        if (args.Length != 3 && !(args.Length == 4 && args[3] == "--tray")) return;
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch(EntryPointNotFoundException) {}
        SetCurrentProcessExplicitAppUserModelID(Links.AppId);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new Shell(args));
    }
}

// IFileDialog with FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST.
static class FolderPicker
{
    [ComImport,Guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7")]
    class FileOpenDialog {}
    [ComImport,Guid("42f85136-db7e-439c-85f1-e4075d135fc8"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr hwnd);
        void SetFileTypes(); void SetFileTypeIndex(); void GetFileTypeIndex();
        void Advise(); void Unadvise();
        void SetOptions(uint opts);
        void GetOptions(out uint opts);
        void SetDefaultFolder(); void SetFolder(IShellItem folder); void GetFolder(); void GetCurrentSelection();
        void SetFileName(); void GetFileName();
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetFileNameLabel(); void GetResult(out IShellItem item);
    }
    [ComImport,Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem
    {
        void BindToHandler(); void GetParent();
        void GetDisplayName(uint type, [MarshalAs(UnmanagedType.LPWStr)] out string name);
    }
    [DllImport("shell32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern int SHCreateItemFromParsingName(string path, IntPtr context, ref Guid id, out IShellItem item);

    public static string Open(IntPtr owner, bool chinese, string workspace, bool storage=false)
    {
        IFileDialog dialog = (IFileDialog)new FileOpenDialog();
        try
        {
            uint opts; dialog.GetOptions(out opts);
            dialog.SetOptions(opts | 0x20 | 0x40 | 0x800);
            var parent = Directory.GetParent(workspace);
            Guid id = typeof(IShellItem).GUID;
            IShellItem start;
            if (SHCreateItemFromParsingName(parent == null ? workspace : parent.FullName,
                                            IntPtr.Zero, ref id, out start) == 0)
            {
                try { dialog.SetFolder(start); }
                catch (COMException) { /* The parent may have disappeared. Keep the system default. */ }
                finally { Marshal.ReleaseComObject(start); }
            }
            dialog.SetTitle(storage ? (chinese ? "选择空文件夹存放 GCX 数据" : "Choose an empty folder for GCX data") :
                (chinese ? "打开项目文件夹" : "Open project folder"));
            dialog.SetOkButtonLabel(storage ? (chinese ? "选择文件夹" : "Select folder") :
                (chinese ? "打开项目" : "Open project"));
            int result = dialog.Show(owner);
            if (result == unchecked((int)0x800704C7)) return null; // User cancelled.
            Marshal.ThrowExceptionForHR(result);
            IShellItem item; dialog.GetResult(out item);
            try { string path; item.GetDisplayName(0x80058000, out path); return path; }
            finally { Marshal.ReleaseComObject(item); }
        }
        finally { Marshal.ReleaseComObject(dialog); }
    }
}
