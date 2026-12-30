// Check the compiled adapter without looking up or operating any real window.
using System;
using System.Reflection;

static class FocusChecks
{
    static readonly BindingFlags Hidden=BindingFlags.Static|BindingFlags.NonPublic;
    static void Main(string[] args)
    {
        var app=Assembly.LoadFrom(args[0]);
        var factory=app.GetType("GeminiWindow").GetMethod("BackgroundClient",Hidden);
        var client=factory.Invoke(null,null);
        var focus=factory.ReturnType.GetProperty("AutoSetFocus");
        if (Convert.ToInt32(focus.GetValue(client,null))!=0)
            throw new Exception("AutoSetFocus is enabled.");

        var frame=app.GetType("BackgroundWindow");
        var rect=frame.GetNestedType("Rect",BindingFlags.NonPublic);
        var edge=frame.GetMethod("AtEdge",Hidden);
        foreach(int right in new int[] {1920,5360,7680})
        {
            var original=Activator.CreateInstance(rect);
            rect.GetField("left").SetValue(original,-1500);
            rect.GetField("right").SetValue(original,100);
            var result=edge.Invoke(null,new object[] {original,right,-500});
            if ((int)rect.GetField("left").GetValue(result)!=right-1 ||
                (int)rect.GetField("right").GetValue(result)!=right+1599 ||
                (int)rect.GetField("top").GetValue(result)!=-476 ||
                (int)rect.GetField("left").GetValue(original)!=-1500)
                throw new Exception("Unexpected placement.");
        }
        var shell=Assembly.LoadFrom(args[1]).GetType("Shell");
        var retry=(Func<Exception,bool>)Delegate.CreateDelegate(typeof(Func<Exception,bool>),
            shell.GetMethod("TransientStartup",Hidden));
        if (!retry(new Exception("Expecting object to be local")) ||
            !retry(new Exception("controller",new System.Runtime.InteropServices.COMException(
                "Expecting object to be local (0x80263001)",unchecked((int)0x80263001)))) ||
            !retry(new System.Runtime.InteropServices.COMException("disconnected",unchecked((int)0x80010108))) ||
            !retry(new System.Runtime.InteropServices.COMException("aborted",unchecked((int)0x80004004))) ||
            retry(new UnauthorizedAccessException()) || retry(new ArgumentException("Bad profile")) ||
            retry(new System.IO.FileNotFoundException("Missing WebView2 runtime")))
            throw new Exception("Incorrect WebView2 startup retry classification.");
        if(shell.GetMethod("SetForegroundWindow",Hidden)!=null ||
           frame.GetMethod("SetForegroundWindow",Hidden)!=null)
            throw new Exception("Cannot reclaim the user's foreground window.");
    }
}
