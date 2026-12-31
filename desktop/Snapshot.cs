// Separate, disposable renderer. Never expose the console's origin, state or native bridge.
using System;
using System.IO;
using System.Drawing;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

sealed class Snapshot : Form
{
    const string Origin = "https://gcx-snapshot.invalid/";
    readonly string root, page, profile, views;
    static readonly Size DesktopSize=new Size(1440,900), MobileSize=new Size(390,844);
    readonly WebView2 web = new WebView2();
    protected override bool ShowWithoutActivation { get { return true; } }

    public Snapshot(string workspace, string path, string directory, string targets)
    {
        root=Path.GetFullPath(workspace).TrimEnd('\\')+"\\";
        page=Origin+String.Join("/",Array.ConvertAll(path.Split('/'),Uri.EscapeDataString));
        profile=directory;
        views=targets;
        FormBorderStyle=FormBorderStyle.None;
        StartPosition=FormStartPosition.Manual;
        ShowInTaskbar=false;
        Location=new Point(-29000,-29000);
        ClientSize=views=="mobile" ? MobileSize : DesktopSize;
        web.Dock=DockStyle.Fill;
        Controls.Add(web);
        Shown+=Start;
        Environment.ExitCode=1;
    }

    static string Media(string suffix)
    {
        switch (suffix.ToLowerInvariant())
        {
            case ".htm": case ".html": return "text/html; charset=utf-8";
            case ".js": case ".mjs": return "text/javascript; charset=utf-8";
            case ".css": return "text/css; charset=utf-8";
            case ".json": return "application/json";
            case ".jpeg": case ".jpg": return "image/jpeg";
            case ".png": return "image/png";
            case ".gif": return "image/gif";
            case ".webp": return "image/webp";
            case ".avif": return "image/avif";
            case ".svg": return "image/svg+xml";
            case ".ico": return "image/x-icon";
            case ".woff": case ".woff2": case ".ttf": case ".otf": return "font/"+suffix.Substring(1);
            default: return "";
        }
    }
    const string Rules = "Content-Security-Policy: default-src 'self'; connect-src 'self'; img-src 'self' data: blob:; "+
        "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; "+
        "object-src 'none'; frame-src 'none'; worker-src 'none'; base-uri 'self'; form-action 'none'\r\n"+
        "X-Content-Type-Options: nosniff\r\n";

    CoreWebView2WebResourceResponse Resource(CoreWebView2Environment env,CoreWebView2WebResourceRequest request)
    {
        try
        {
            if (request.Method!="GET" || !request.Uri.StartsWith(Origin,StringComparison.Ordinal))
                throw new InvalidDataException();
            string file=root;
            foreach (var part in Uri.UnescapeDataString(new Uri(request.Uri).AbsolutePath.TrimStart('/')).Split('/'))
            {
                if (part.Length==0 || part.StartsWith(".") || part.TrimEnd(' ','.')!=part ||
                    part.IndexOfAny(Path.GetInvalidFileNameChars())>=0 ||
                    Regex.IsMatch(part,@"^(con|nul|prn|aux|com\d|lpt\d)(\.|$)",RegexOptions.IgnoreCase))
                    throw new InvalidDataException();
                file=Path.Combine(file,part);
                if ((File.GetAttributes(file)&FileAttributes.ReparsePoint)!=0) throw new InvalidDataException();
            }
            string type=Media(Path.GetExtension(file));
            if (type=="" || !Path.GetFullPath(file).StartsWith(root,StringComparison.OrdinalIgnoreCase) ||
                new FileInfo(file).Length>16*1024*1024) throw new InvalidDataException();
            return env.CreateWebResourceResponse(new MemoryStream(File.ReadAllBytes(file)),200,"OK",
                Rules+"Content-Type: "+type+"\r\n");
        }
        catch (Exception) { return env.CreateWebResourceResponse(null,403,"Blocked",Rules); }
    }
    async Task<string> Frame(CoreWebView2 core, Size size)
    {
        ClientSize=size;
        var ready=new TaskCompletionSource<bool>();
        EventHandler<CoreWebView2NavigationCompletedEventArgs> loaded=(s,e)=>ready.TrySetResult(e.IsSuccess && e.HttpStatusCode==200);
        core.NavigationCompleted+=loaded;
        core.Navigate(page);
        try
        {
            if (await Task.WhenAny(ready.Task,Task.Delay(9000))!=ready.Task || !ready.Task.Result)
                throw new InvalidDataException();
        }
        finally { core.NavigationCompleted-=loaded; }
        await Task.Delay(900);
        if (core.Source!=page) throw new InvalidDataException();
        using (var stream=new MemoryStream())
        {
            await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,stream);
            return Convert.ToBase64String(stream.ToArray());
        }
    }
    async void Start(object sender,EventArgs args)
    {
        try
        {
            // A native Windows scrollbar can consume 30px from a 390px viewport.
            var options=new CoreWebView2EnvironmentOptions("--hide-scrollbars --disable-background-networking --disable-quic --host-resolver-rules=\"MAP * ~NOTFOUND\" --proxy-server=127.0.0.1:1 --proxy-bypass-list=<-loopback>");
            var env=await CoreWebView2Environment.CreateAsync(null,profile,options);
            await web.EnsureCoreWebView2Async(env);
            var core=web.CoreWebView2;
            core.Settings.IsWebMessageEnabled=false;
            core.Settings.AreHostObjectsAllowed=false;
            core.Settings.AreDevToolsEnabled=false;
            core.Settings.AreDefaultScriptDialogsEnabled=false;
            core.Settings.IsPasswordAutosaveEnabled=false;
            core.Settings.IsGeneralAutofillEnabled=false;
            core.IsMuted=true;
            core.NavigationStarting+=(s,n)=>{ if(n.Uri!=page) n.Cancel=true; };
            core.FrameNavigationStarting+=(s,n)=>n.Cancel=true;
            core.NewWindowRequested+=(s,n)=>n.Handled=true;
            core.PermissionRequested+=(s,n)=>n.State=CoreWebView2PermissionState.Deny;
            core.DownloadStarting+=(s,n)=>n.Cancel=true;
            core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);
            core.WebResourceRequested+=(s,n)=>n.Response=Resource(env,n.Request);
            using (var graphics=CreateGraphics()) web.ZoomFactor=96.0/graphics.DpiX;
            if (views!="mobile") Console.WriteLine(await Frame(core,DesktopSize));
            if (views!="desktop") Console.WriteLine(await Frame(core,MobileSize));
            Environment.ExitCode=0;
        }
        catch (Exception e) { Console.Error.WriteLine(e.GetType().Name+" "+e.HResult); }
        finally { web.Dispose(); Close(); }
    }
}
