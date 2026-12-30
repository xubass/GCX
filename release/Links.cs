// Keep Windows shortcuts and the WebView host on the same taskbar identity.
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

static partial class Links
{
    public const string AppId = "GCX.Desktop";

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class Shortcut {}
    [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellLink
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int size, IntPtr data, int flags);
        void GetIDList(); void SetIDList(); void GetDescription();
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetWorkingDirectory();
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string path);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder arguments, int size);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string args);
        void GetHotkey(); void SetHotkey(); void GetShowCmd(); void SetShowCmd(); void GetIconLocation();
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int index);
        void SetRelativePath(); void Resolve();
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
    }

    [StructLayout(LayoutKind.Sequential, Pack=4)]
    struct Key { public Guid format; public uint id; }
    [StructLayout(LayoutKind.Explicit, Size=24)]
    struct Value { [FieldOffset(0)] public ushort type; [FieldOffset(8)] public IntPtr text; }
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        void GetCount(); void GetAt();
        void GetValue(ref Key key, out Value value);
        void SetValue(ref Key key, ref Value value);
        void Commit();
    }

    [DllImport("shell32.dll", ExactSpelling=true, PreserveSig=false)]
    static extern void SHGetPropertyStoreForWindow(IntPtr window, ref Guid iid,
        [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);

    static void WriteAppId(IPropertyStore store, bool clear = false)
    {
        // PKEY_AppUserModel_ID. VT_EMPTY releases the window's copy on teardown.
        var key = new Key {format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), id = 5};
        var value = clear ? new Value() :
            new Value {type = (ushort)VarEnum.VT_LPWSTR, text = Marshal.StringToCoTaskMemUni(AppId)};
        try { store.SetValue(ref key, ref value); }
        finally { Marshal.FreeCoTaskMem(value.text); }
    }

    // A packaged parent can cause Explorer to group the host under the parent
    // despite the process AppID. Bind each HWND directly to the pinned shortcut.
    public static void SetWindowAppId(IntPtr window, bool clear = false)
    {
        try
        {
            var iid = typeof(IPropertyStore).GUID;
            IPropertyStore store;
            SHGetPropertyStoreForWindow(window, ref iid, out store);
            try { WriteAppId(store, clear); } // Window properties take effect immediately.
            finally { Marshal.ReleaseComObject(store); }
        }
        // Keep the process AppID as a fallback if the shell is unavailable.
        catch (COMException) {}
        catch (UnauthorizedAccessException) {}
    }

    static bool Ours(string file, string target, string arguments=null)
    {
        IShellLink link = (IShellLink)new Shortcut();
        try
        {
            ((IPersistFile)link).Load(file, 0);
            var path = new StringBuilder(1024);
            link.GetPath(path, path.Capacity, IntPtr.Zero, 0);
            if (!String.Equals(path.ToString(), target, StringComparison.OrdinalIgnoreCase)) return false;
            if (arguments == null) return true;
            var actual = new StringBuilder(1024);
            link.GetArguments(actual, actual.Capacity);
            return actual.ToString() == arguments;
        }
        finally { Marshal.FinalReleaseComObject(link); }
    }

    // Only the current user's shortcut to the stable GCX launcher is managed.
    // The web UI supplies a boolean, never a filename or command line.
    public static bool Startup(string launcher, bool? enable)
    {
#if TRIAL
        string directory = Path.Combine(Environment.GetEnvironmentVariable("GCX_TRIAL"), "Startup");
#else
        string directory = Environment.GetFolderPath(Environment.SpecialFolder.Startup);
#endif
        if (String.IsNullOrEmpty(directory)) throw new IOException("Missing Windows startup folder.");
        string file = Path.Combine(directory, "GCX.lnk");
        if (File.Exists(file) && !Ours(file, launcher, "--tray"))
            throw new IOException("Startup shortcut belongs to another program.");
        if (enable.HasValue && enable.Value != File.Exists(file))
            Update(directory, "GCX", launcher, "--tray", !enable.Value);
        return File.Exists(file) && Ours(file, launcher, "--tray");
    }

    public static void Update(string directory, string title, string target, string args, bool remove)
    {
        string file = Path.Combine(directory, title + ".lnk");
        if (File.Exists(file) && !Ours(file, target)) return;
        if (remove)
        {
            if (File.Exists(file)) File.Delete(file);
            return;
        }
        Directory.CreateDirectory(directory);
        IShellLink link = (IShellLink)new Shortcut();
        try
        {
            link.SetPath(target);
            link.SetWorkingDirectory(Path.GetDirectoryName(target));
            link.SetDescription(title);
            link.SetArguments(args);
            link.SetIconLocation(target, 0);
            if (args == "")
            {
                var properties = (IPropertyStore)link;
                WriteAppId(properties);
                properties.Commit();
            }
            ((IPersistFile)link).Save(file, true);
        }
        finally { Marshal.FinalReleaseComObject(link); }
    }
}
