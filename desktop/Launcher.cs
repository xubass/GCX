// Build in the project root using the .NET Framework compiler:
// csc /nologo /target:winexe /optimize+ /codepage:65001 /win32icon:ui\gcx.ico /out:GCX.exe desktop\Launcher.cs
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyProduct("GCX")]
[assembly: System.Reflection.AssemblyTitle("GCX")]

static class Launcher
{
    // Valid Windows file names cannot contain quotes. Double any trailing
    // backslash (including the one in a drive root) before the closing quote.
    static string QuotePath(string path)
    {
        string full = Path.GetFullPath(path);
        string trimmed = full.TrimEnd('\\');
        return "\"" + trimmed + new string('\\', 2 * (full.Length - trimmed.Length)) + "\"";
    }

    [STAThread]
    static void Main(string[] args)
    {
        try
        {
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            string script = Path.Combine(dir, "console.pyw");
            if (!File.Exists(script)) throw new FileNotFoundException("Missing console.pyw", script);
            string parameters = QuotePath(script);
            if (args.Length > 0) parameters += " " + QuotePath(args[0]);
            using (Process.Start(new ProcessStartInfo("pythonw.exe", parameters) {
                WorkingDirectory = dir, UseShellExecute = false, CreateNoWindow = true
            })) {}
        }
        catch (Exception ex)
        {
            MessageBox.Show("无法启动 GCX，请检查项目文件和 Python 安装。\n" +
                "Could not start GCX. Check the project files and Python installation.\n\n" +
                ex.Message, "GCX", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
