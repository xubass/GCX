// Extract the Windows UI Automation interop types for csc /link.
// This is a build tool only. The generated assembly is embedded, not registered.
using System;
using System.IO;
using System.Reflection;
using System.Reflection.Emit;
using System.Runtime.InteropServices;

sealed class ImportAutomation : ITypeLibImporterNotifySink
{
    [DllImport("oleaut32.dll", CharSet=CharSet.Unicode, PreserveSig=false)]
    static extern void LoadTypeLibEx(string file, int registration,
        [MarshalAs(UnmanagedType.Interface)] out object library);

    public void ReportEvent(ImporterEventKind kind, int code, string message)
    {
        if (kind == ImporterEventKind.ERROR_REFTOINVALIDTYPELIB)
            throw new InvalidOperationException(message);
    }
    public Assembly ResolveRef(object library)
    {
        throw new InvalidOperationException("Unexpected dependency in Windows UI Automation.");
    }

    public static void Main()
    {
        object library;
        LoadTypeLibEx(Path.Combine(Environment.SystemDirectory,"UIAutomationCore.dll"),2,out library);
        const string target="GCX.Automation.dll";
        var builder = new TypeLibConverter().ConvertTypeLibToAssembly(library,target,
            TypeLibImporterFlags.ImportAsX64,new ImportAutomation(),null,null,"NativeUI",null);
        builder.Save(target);
    }
}
