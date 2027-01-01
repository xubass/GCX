// Offline per-user installer and stable desktop launcher. Only active.json selects
// the running release. A version can be staged without closing live projects.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using Microsoft.Win32;

sealed class State
{
    public string Current { get; set; }
    public string Previous { get; set; }
    public string Source { get; set; }
    public string Python { get; set; }
}

static class Windows
{
    const string RegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\GCX";
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    static readonly Regex Identity = new Regex(@"\A[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-[a-f0-9]{16}\z");
    static string Folder(Environment.SpecialFolder value) { return Environment.GetFolderPath(value); }
#if TRIAL
    static readonly string Sandbox = Path.GetFullPath(Environment.GetEnvironmentVariable("GCX_TRIAL"));
    static readonly string Home = Path.Combine(Sandbox, "Programs", "GCX");
    static readonly string Desktop = Path.Combine(Sandbox, "Desktop");
    static readonly string Menu = Path.Combine(Sandbox, "Menu");
#else
    static readonly string Home = Path.Combine(Folder(Environment.SpecialFolder.LocalApplicationData), "Programs", "GCX");
    static readonly string Desktop = Folder(Environment.SpecialFolder.DesktopDirectory);
    static readonly string Menu = Folder(Environment.SpecialFolder.Programs);
#endif
    static readonly string Versions = Path.Combine(Home, "versions");
    static readonly string Active = Path.Combine(Home, "active.json");
    static readonly string Launcher = Path.Combine(Home, "GCX.exe");
    static bool quiet;

    static string VersionOf(string id) { return id.Split('-')[0]; }
    static string Quote(string input)
    {
        if (input.Contains("\"")) throw new ArgumentException("文件路径含有无效字符。");
        int tail = input.Length - input.TrimEnd('\\').Length;
        return "\"" + input + new string('\\', tail) + "\"";
    }
    static void Plain(string path)
    {
        if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("请勿将 GCX 安装目录或文件替换为链接。");
    }
    static string Release(string id)
    {
        if (String.IsNullOrEmpty(id) || !Identity.IsMatch(id)) throw new IOException("GCX 版本记录无效，请重新运行安装包。");
        string path = Path.Combine(Versions, id);
        if (Directory.Exists(path)) Plain(path);
        return path;
    }
    static State Read()
    {
        Plain(Home);
        Plain(Versions);
        Plain(Active);
        var state = Json.Deserialize<State>(File.ReadAllText(Active, Utf8));
        Release(state.Current);
        if (!String.IsNullOrEmpty(state.Previous)) Release(state.Previous);
        return state;
    }
    static void Replace(string temp, string file)
    {
        if (File.Exists(file)) File.Replace(temp, file, null);
        else File.Move(temp, file);
    }
    static string Hash(Stream stream)
    {
        using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }
    static string Digest(string file) { using (var stream = File.OpenRead(file)) return Hash(stream); }
    static bool Confirm(string body)
    {
        return MessageBox.Show(body, "GCX", MessageBoxButtons.OKCancel, MessageBoxIcon.Information) == DialogResult.OK;
    }
    static void Report(string text, bool error = false)
    {
        if (!quiet) MessageBox.Show(text, "GCX", MessageBoxButtons.OK, error ? MessageBoxIcon.Error : MessageBoxIcon.Information);
        else
        {
            try
            {
                var writer = error ? Console.OpenStandardError() : Console.OpenStandardOutput();
                byte[] data = Utf8.GetBytes(text + "\n");
                writer.Write(data, 0, data.Length);
                writer.Flush();
            }
            catch (IOException) {}
        }
    }
    static ProcessStartInfo Command(string exe, string arguments, string cwd)
    {
        return new ProcessStartInfo(exe, arguments) { WorkingDirectory=cwd, UseShellExecute=false, CreateNoWindow=true };
    }
    static string Run(string exe, string arguments, string cwd, bool progress = false)
    {
        var start = Command(exe, arguments, cwd);
        start.RedirectStandardOutput = start.RedirectStandardError = true;
        start.StandardOutputEncoding = start.StandardErrorEncoding = Utf8;
        using (var process = Process.Start(start))
        {
            var errors = process.StandardError.ReadToEndAsync();
            string output = "";
            if (progress)
            {
                string line;
                while ((line = process.StandardOutput.ReadLine()) != null)
                    if (line.StartsWith("GCX_STAGE ", StringComparison.Ordinal)) Report(line);
            }
            else output = process.StandardOutput.ReadToEnd();
            process.WaitForExit();
            string detail = errors.Result.Trim();
            if (process.ExitCode != 0)
                throw new IOException(detail.Length == 0 ? "操作失败，请检查可用磁盘空间和安装包。" :
                    detail.Substring(Math.Max(0, detail.Length - 700)));
            return output.Trim();
        }
    }

    static void Register(string version, bool remove)
    {
        Links.Update(Desktop, "GCX", Launcher, "", remove);
        Links.Update(Menu, "GCX", Launcher, "", remove);
        Links.Update(Menu, "GCX 回退版本", Launcher, "--rollback", remove);
        if (remove)
        {
            // An unrelated shortcut must never be removed or block uninstall.
            try { Links.Startup(Launcher, false); } catch (IOException) {}
        }
#if !TRIAL
        if (remove)
        {
            using (var key = Registry.CurrentUser.OpenSubKey(RegistryPath))
                if (key == null || !Home.Equals(key.GetValue("InstallLocation"))) return;
            Registry.CurrentUser.DeleteSubKey(RegistryPath, false);
            return;
        }
        using (var key = Registry.CurrentUser.CreateSubKey(RegistryPath))
        {
            key.SetValue("DisplayName", "GCX");
            key.SetValue("DisplayIcon", Quote(Launcher) + ",0");
            key.SetValue("Publisher", "GCX");
            key.SetValue("DisplayVersion", version);
            key.SetValue("InstallLocation", Home);
            key.SetValue("UninstallString", Quote(Launcher) + " --uninstall");
            key.SetValue("NoModify", 1);
            key.SetValue("NoRepair", 1);
        }
#endif
    }
    static void Activate(State before, State next)
    {
        string release = Release(next.Current);
        string options = before != null && before.Current == next.Current ? "" : " --backup";
#if SETUP
        if (!quiet) options += " --interactive";
#endif
        string check = Run(Path.Combine(release, "runtime", "python.exe"), "-B -X utf8 verify.py" + options, release);
        if (!check.EndsWith("OK", StringComparison.Ordinal)) throw new IOException("安装包或备份未通过检查。");
        string pointer = Active + ".new";
        string boot = Launcher + ".new";
#if SETUP
        string bundled = Path.Combine(release, "GCX.exe");
#endif
        File.WriteAllText(pointer, Json.Serialize(next), Utf8);
        try
        {
#if SETUP
            if (!File.Exists(Launcher) || Digest(Launcher) != Digest(bundled))
            {
                File.Copy(bundled, boot, true);
                Replace(boot, Launcher);
            }
#endif
            Register(VersionOf(next.Current), false);
            Replace(pointer, Active);
        }
        catch
        {
            if (before != null) Register(VersionOf(before.Current), false);
            else Register("", true);
            throw;
        }
        finally
        {
            File.Delete(pointer);
            File.Delete(boot);
        }
    }

    static bool Busy(string path)
    {
        foreach (string name in new[]{@"runtime\python.exe", @"runtime\pythonw.exe", @"native\gcx-host\GCX.exe", @"native\GeminiWindow.exe"})
        {
            string file = Path.Combine(path, name);
            if (!File.Exists(file)) continue;
            try { using (File.Open(file, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) {} }
            catch (IOException) { return true; }
            catch (UnauthorizedAccessException) { return true; }
        }
        return false;
    }

    static void RemoveEmpty(string dir)
    {
        if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir);
    }
    // Delete only installed files from a GCX release. Never recurse into user
    // directories, unknown versions, junctions, or the separate data folder.
    static void RemoveVersion(string id)
    {
        string dir = Release(id);
        string manifest = Path.Combine(dir, "files.json");
        if (!File.Exists(manifest) || !File.Exists(Path.Combine(dir, "release.json"))) return;
        Plain(manifest);
        var files = Json.Deserialize<System.Collections.Generic.Dictionary<string,string>>(File.ReadAllText(manifest, Utf8));
        foreach (var item in files.OrderByDescending(x => x.Key.Length))
        {
            if (!Regex.IsMatch(item.Key, @"\A[\w./-]+\z") || item.Key.Split('/').Any(s => s=="" || s=="." || s==".."))
                throw new IOException("安装文件列表无效。");
            string file = Path.GetFullPath(Path.Combine(dir, item.Key));
            if (!file.StartsWith(dir + "\\", StringComparison.OrdinalIgnoreCase) || !File.Exists(file)) continue;
            string parent = Path.GetDirectoryName(file);
            for (string p=parent; p!=dir; p=Path.GetDirectoryName(p)) Plain(p);
            Plain(file);
            if (Digest(file) == item.Value) File.Delete(file);
            for (string p=parent; p!=dir; p=Path.GetDirectoryName(p)) RemoveEmpty(p);
        }
        File.Delete(manifest);
        RemoveEmpty(dir);
    }
    static string[] Installed()
    {
        return Directory.GetDirectories(Versions).Select(p => Path.GetFileName(p)).Where(n => Identity.IsMatch(n)).ToArray();
    }

#if SETUP
    static void Extract(string path)
    {
        // Extract only a locally built, hash-checked payload into a fresh directory.
        using (var data = Assembly.GetExecutingAssembly().GetManifestResourceStream("gcx.zip"))
        {
            if (Hash(data) != Package.Hash) throw new IOException("安装包校验失败，当前版本未变更。");
            data.Position = 0;
            using (var archive = new ZipArchive(data, ZipArchiveMode.Read))
                archive.ExtractToDirectory(path);
        }
    }

    static void Install(string[] args)
    {
        int index = Array.IndexOf(args, "--local");
        if (index < 0 && !quiet && !Confirm("将为当前账户安装 GCX " + Package.Version +
            "。\n\n" + Home + "\n\n程序会先备份已有数据库，保留项目、历史和设置。")) return;
        Directory.CreateDirectory(Home);
        Plain(Home);
        if (!File.Exists(Active) && Directory.EnumerateFileSystemEntries(Home).Any(p => p != Versions))
            throw new IOException("安装位置已有其他文件，未覆盖。");
        Directory.CreateDirectory(Versions);
        Plain(Versions);
        State old = File.Exists(Active) ? Read() : null;
        // Recheck both identities inside the install mutex. A concurrent
        // rollback or a different installer invalidates the user's selection.
        int update = Array.IndexOf(args, "--update-from");
        if (update >= 0 && (!quiet || index >= 0 || old == null || args.Length != update + 3 ||
            args[update+1] != old.Current || args[update+2] != Package.Id ||
            new Version(Package.Version) <= new Version(VersionOf(old.Current))))
            throw new IOException("已安装版本或更新包已改变，请重新检查更新。");
        State state = new State { Current=Package.Id };
        if (old != null)
        {
            if (new Version(Package.Version) < new Version(VersionOf(old.Current)))
                throw new IOException("已安装较新的 GCX，请在“版本与更新”中回退。");
            if (VersionOf(old.Current) == Package.Version && old.Current != Package.Id)
                throw new IOException("同一版本号对应了不同的代码，请提高版本号。");
            state.Previous = old.Current == Package.Id ? old.Previous : old.Current;
            state.Source = old.Source;
            state.Python = old.Python;
        }
        if (index >= 0)
        {
            string source = Path.GetFullPath(args[index+1]), python = Path.GetFullPath(args[index+2]);
            if (!File.Exists(Path.Combine(source, "release", "publish.py")) || !File.Exists(python) ||
                !Path.GetFileName(python).Equals("python.exe",StringComparison.OrdinalIgnoreCase))
                throw new IOException("请从本机 GCX 开发目录运行发布工具。");
            state.Source = source;
            state.Python = python;
        }
        string release = Release(Package.Id);
        bool fresh = !Directory.Exists(release);
        if (fresh)
        {
            string stage = Path.Combine(Versions, ".stage-" + Guid.NewGuid().ToString("N"));
            try
            {
                Extract(stage);
                Directory.Move(stage, release);
            }
            finally
            {
                if (Directory.Exists(stage)) { Plain(stage); Directory.Delete(stage, true); }
            }
        }
        try { Activate(old, state); }
        catch
        {
            if (fresh && (old == null || (old.Current != Package.Id && old.Previous != Package.Id)))
                try { RemoveVersion(Package.Id); } catch (Exception) {}
            throw;
        }
        foreach (string id in Installed())
        {
            if (id == state.Current || id == state.Previous) continue;
            try { if (!Busy(Release(id))) RemoveVersion(id); }
            catch (Exception) { /* An older program can still be closing. */ }
        }
        Report("GCX " + Package.Version + " 已安装。\n\n从桌面或开始菜单打开 GCX。已有窗口可以继续使用，下次打开时切换到安装的版本。");
    }
#else
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);

    delegate bool EnumCallback(IntPtr window, IntPtr parameter);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumCallback callback, IntPtr parameter);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern IntPtr GetProp(IntPtr window, string name);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr window, int message, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(uint process);

    // Process.MainWindowHandle only reports visible windows. Match the marked
    // top-level form for this installation, never a WebView or a tray menu.
    static IntPtr FindShell(int pid)
    {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, unused) => {
            uint owner;
            GetWindowThreadProcessId(window, out owner);
            if (owner != (uint)pid || GetProp(window, "GCX.Desktop.MainWindow") == IntPtr.Zero) return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    static bool ActivateWindow(bool background)
    {
        int thisProcess;
        using (var self = Process.GetCurrentProcess()) thisProcess = self.Id;
        foreach (var process in Process.GetProcessesByName("GCX"))
        using (process)
        {
            try
            {
                if (process.Id == thisProcess) continue;
                string path = process.MainModule.FileName;
                if (!path.StartsWith(Versions + "\\", StringComparison.OrdinalIgnoreCase) ||
                    !path.EndsWith(@"\native\gcx-host\GCX.exe", StringComparison.OrdinalIgnoreCase)) continue;
                IntPtr window = FindShell(process.Id);
                if (window != IntPtr.Zero)
                {
                    if (background) return true;
                    AllowSetForegroundWindow((uint)process.Id);
                    return PostMessage(window, 0x8000 + 0x47, IntPtr.Zero, IntPtr.Zero);
                }
                // Pre-tray releases can still be running during an update.
                window = process.MainWindowHandle;
                if (window == IntPtr.Zero) continue;
                if (background) return true;
                if (IsIconic(window)) ShowWindowAsync(window, 9);
                SetForegroundWindow(window);
                return true;
            }
            catch (System.ComponentModel.Win32Exception) {}
            catch (InvalidOperationException) {}
        }
        return false;
    }

    static void Start(string[] args)
    {
        State state = Read();
        bool background = args.Length == 1 && args[0] == "--tray";
        if ((background || args.Length == 0) && ActivateWindow(background)) return;
        string dir = Release(state.Current);
        var start = Command(Path.Combine(dir, "runtime", "pythonw.exe"),
            "-B -X utf8 " + Quote(Path.Combine(dir, "console.pyw")) +
            (args.Length == 0 || background ? "" : " " + Quote(Path.GetFullPath(args[0]))), dir);
        if (background) start.EnvironmentVariables["GCX_START_IN_TRAY"] = "1";
        using (Process.Start(start)) {}
    }

    static void Rollback()
    {
        State old = Read();
        if (String.IsNullOrEmpty(old.Previous)) { Report("尚未发布过更新，没有可回退的版本。"); return; }
        string previous = VersionOf(old.Previous);
        if (!quiet && !Confirm("切回 GCX " + previous + "？\n\n将备份数据库，保留最新历史。下次打开时生效。")) return;
        Activate(old, new State { Current=old.Previous, Previous=old.Current, Source=old.Source, Python=old.Python });
        Report("已切换到 GCX " + previous + "。请在任务结束后右键托盘图标，选择“退出 GCX”，再重新打开。");
    }

    static void Publish()
    {
        State state = Read();
        if (quiet && Environment.GetEnvironmentVariable("GCX_LOCAL_CURRENT") != null &&
            (state.Current != Environment.GetEnvironmentVariable("GCX_LOCAL_CURRENT") ||
             state.Source != Environment.GetEnvironmentVariable("GCX_LOCAL_SOURCE") ||
             state.Python != Environment.GetEnvironmentVariable("GCX_LOCAL_PYTHON")))
            throw new IOException("本地更新配置已改变，请重新确认开发目录。");
        if (String.IsNullOrEmpty(state.Source) || String.IsNullOrEmpty(state.Python))
            throw new IOException("请从开发目录运行“一键更新 GCX.cmd”。");
        string script = Path.Combine(state.Source, "release", "publish.py");
        if (!File.Exists(script) || !File.Exists(state.Python))
            throw new IOException("开发目录或 Python 已移动。请在新的开发目录运行“一键更新 GCX.cmd”。");
        if (!quiet && !Confirm("将运行以下本地脚本，打包并安装开发目录中的代码。\n\n" + script +
            "\n\n请确认你信任该目录中的改动。窗口和任务将继续运行。")) return;
        // The requesting GCX window owns the progress UI. Keep this worker off
        // the installation mutex and out of the way of the stable launcher.
        string options = "-B -I -X utf8 " + Quote(script) + " --install --quiet";
#if TRIAL
        options += " --trial";
#endif
        Run(state.Python, options, state.Source, quiet);
        var result = Read();
        Report(result.Current == state.Current ? "源码没有变化，当前已是 GCX " + VersionOf(result.Current) + "。" :
            "GCX " + VersionOf(result.Current) + " 已就绪。请在“设置 → 版本与更新”中重启 GCX。");
    }

    static void Uninstall()
    {
        Read();
        if (Application.ExecutablePath.Equals(Launcher, StringComparison.OrdinalIgnoreCase))
        {
            // Windows holds the running image open. Run the same uninstaller from TEMP.
            string temp = Path.Combine(Path.GetTempPath(), "GCX-remove-" + Guid.NewGuid().ToString("N") + ".exe");
            File.Copy(Launcher, temp, false);
            using (Process.Start(Command(temp, "--uninstall", Path.GetTempPath()))) {}
            return;
        }
        if (Digest(Application.ExecutablePath) != Digest(Launcher)) throw new IOException("卸载程序版本不匹配。");
#if TRIAL
        if (!quiet)
#endif
        if (!Confirm("卸载 GCX？\n\n将移除本机安装的程序和快捷方式，保留全部项目、聊天、备份、设置和开发目录。")) return;
        var installed = Installed();
        if (installed.Any(id => Busy(Release(id)))) throw new IOException("请先右键托盘图标，选择“退出 GCX”，再卸载。GCX 仍在使用中。");
        foreach (string id in installed) RemoveVersion(id);
        Register("", true);
        File.Delete(Launcher);
        File.Delete(Active);
        RemoveEmpty(Versions);
        RemoveEmpty(Home);
        Report("已卸载 GCX，用户数据已保留。");
    }
#endif

    [STAThread]
    static int Main(string[] args)
    {
        quiet = args.Contains("--quiet");
        try
        {
#if TRIAL
            Environment.SetEnvironmentVariable("GCX_HOME", Path.Combine(Sandbox, "UserData"));
#endif
            Application.EnableVisualStyles();
#if !SETUP
            string op = args.Length == 0 ? "" : args[0];
            if (op == "--publish")
            {
                if (Application.ExecutablePath.Equals(Launcher, StringComparison.OrdinalIgnoreCase))
                {
                    string dir = Release(Read().Current);
                    using (Process.Start(Command(Path.Combine(dir, "GCX.exe"), "--publish", dir))) {}
                }
                else Publish();
                return 0;
            }
            if (op != "--rollback" && op != "--uninstall") { Start(args); return 0; }
#endif
            using (var gate = new Mutex(false, @"Local\GCX.Install." +
                System.Security.Principal.WindowsIdentity.GetCurrent().User.Value))
            {
                try
                {
                    if (!gate.WaitOne(5000)) throw new IOException("GCX 正在执行另一项安装或更新，请稍后重试。");
                }
                catch (AbandonedMutexException) {}
                try
                {
#if SETUP
                    Install(args);
#else
                    if (op == "--rollback") Rollback();
                    else Uninstall();
#endif
                }
                finally { gate.ReleaseMutex(); }
            }
            return 0;
        }
        catch (Exception ex)
        {
            Report("GCX 未能完成操作。\n\n" + ex.GetBaseException().Message, true);
            return 1;
        }
    }
}
