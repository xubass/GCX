// Upload only GCX's reviewed temporary JPEG copies. Never type into the focused
// window, use the clipboard or accept an arbitrary path from a task/renderer.
using System;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Threading;
using System.Windows.Automation;
using UI = NativeUI;
using AutomationElement = NativeUI.IUIAutomationElement;

partial class GeminiWindow
{
    const string UploadFocus="Gemini needs to be in front to attach images. Nothing was sent. Restore Gemini and try again.";
    const string UploadCopy="GCX could not verify the local image copies. Nothing was sent. Choose the images again.";
    const string UploadMenu="GCX could not open the upload menu in Gemini. Nothing was sent. Check the task window.";
    const string UploadPicker="GCX could not confirm the file selection. Nothing was sent. Close any open file picker and try again.";
    const string UploadMissing="No images appeared in Gemini. Nothing was sent. Check Gemini and try again.";
    const string UploadFailed="Gemini could not verify the selected images. Nothing was sent. Check the attachment area in Gemini.";
    const string UploadDraft="Gemini did not confirm the message with its images. Nothing was sent. Check the draft and attachments in Gemini.";
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h,int cmd);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    static IntPtr uploadRestored, previousFocus;
    static uint previousProcess;
    static void PrepareUploadWindow(IntPtr h)
    {
        // Chromium requires an active window for its native file picker.
        // Only a reviewed attachment turn is allowed to restore the window.
        previousFocus=GetForegroundWindow();
        GetWindowThreadProcessId(previousFocus,out previousProcess);
        if (IsIconic(h)) { uploadRestored=h; ShowWindow(h,9); }
        for (int i=0;i<10 && GetForegroundWindow()!=h;i++) {
            // The foreground host grants this worker permission over its own
            // pipe. Wait briefly for that handoff without cycling the window.
            if (i%3==0 && previousFocus==GetForegroundWindow()) SetForegroundWindow(h);
            Thread.Sleep(100);
        }
        if (GetForegroundWindow()!=h || IsIconic(h)) throw new Exception(UploadFocus);
        Thread.Sleep(450);
    }
    static void RestoreAfterUpload()
    {
        if (uploadRestored==IntPtr.Zero) return;
        try
        {
            if (Picker(uploadRestored)==IntPtr.Zero && Windows().Single()==uploadRestored) {
                uint owner;
                if (GetForegroundWindow()==uploadRestored && previousFocus!=uploadRestored &&
                    previousFocus!=IntPtr.Zero && IsWindowVisible(previousFocus) && !IsIconic(previousFocus) &&
                    GetWindowThreadProcessId(previousFocus,out owner)!=0 && owner==previousProcess)
                    SetForegroundWindow(previousFocus);
                // Ask Gemini's own window thread to minimize so it can also
                // relinquish foreground activation before background reads.
                IntPtr unused;
                SendMessageTimeout(uploadRestored,0x112,(IntPtr)0xf020,(string)null,2,1000,out unused);
                if (!IsIconic(uploadRestored)) ShowWindow(uploadRestored,6);
                uploadRestored=IntPtr.Zero;
            }
        }
        catch (Exception) { }
    }
    static void TrackPictureReply(IntPtr window)
    {
        if (uploadRestored!=window) return;
        // Keep Chromium painting via the same guard as an ordinary task.
        // Once Send has been invoked, a failure here can only lead to reads.
        Thread.Sleep(550);
        RestoreAfterUpload();
        Thread.Sleep(280);
        if (uploadRestored!=IntPtr.Zero || !IsIconic(window) || Windows().Single()!=window) return;
        background.Dispose();
        background=BackgroundWindow.Prepare(window);
    }
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr hwnd, uint command);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd,StringBuilder name,int size);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32.dll")] static extern IntPtr GetDlgItem(IntPtr dialog,int id);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern IntPtr FindWindowEx(IntPtr h,IntPtr after,string kind,string name);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h,int msg,IntPtr w,string text,int flags,int timeout,out IntPtr result);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h,int msg,IntPtr w,StringBuilder text,int flags,int timeout,out IntPtr result);
    [DllImport("user32.dll")] static extern bool EnumWindows(WindowTest fn,IntPtr arg);
    delegate bool WindowTest(IntPtr hwnd,IntPtr arg);
    static string ClassOf(IntPtr hwnd)
    {
        var name=new StringBuilder(64);
        GetClassName(hwnd,name,name.Capacity);
        return name.ToString();
    }
    static string ControlText(IntPtr control)
    {
        var text=new StringBuilder(4096);
        IntPtr length;
        if (SendMessageTimeout(control,13,(IntPtr)text.Capacity,text,2,1000,out length)==IntPtr.Zero ||
            length.ToInt64()>=text.Capacity-1) throw new Exception(UploadFailed);
        return text.ToString();
    }
    static bool SameClient(uint owner,uint other)
    {
        if (owner==other) return true;
        // Gemini 1.29 brokers native pickers in a separate Gemini.exe process.
        try
        {
            using (var source=System.Diagnostics.Process.GetProcessById((int)owner))
            using (var broker=System.Diagnostics.Process.GetProcessById((int)other))
                return source.MainModule.FileName.Equals(broker.MainModule.FileName,StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception) { return false; }
    }

    static IntPtr Picker(IntPtr owner)
    {
        uint pid;
        GetWindowThreadProcessId(owner,out pid);
        var found=new List<IntPtr>();
        EnumWindows(delegate(IntPtr h,IntPtr arg) {
            uint other;
            if (IsWindowVisible(h) && GetWindow(h,4)==owner &&
                GetWindowThreadProcessId(h,out other)!=0 && ClassOf(h)=="#32770" && SameClient(pid,other))
            {
                found.Add(h);
            }
            return true;
        }, IntPtr.Zero);
        if (found.Count>1) throw new Exception(UploadFailed);
        return found.SingleOrDefault();
    }
    // Call only after matching every attachment. Images alone can enable
    // Send, even when the only editor text is a rotating placeholder.
    static bool BlankWithPictures(AutomationElement doc,View view)
    {
        return view.editorText=="" || (BlankEditor(view.editor.CachedClassName) &&
            (!HasDraft(view.editorText,false,true,view.editor.CachedClassName) ||
             HasEmptyPrompt(doc,view,verifiedPictures:true)));
    }
    static bool ImageAction(string label)
    {
        return label.Length<256 && Regex.IsMatch(label,
            @"^(移除(附件|文件|图片|檔案|圖片)?|删除(文件|附件|图片)|Remove( file| attachment| image)?)(?:$|[：: ])",
            RegexOptions.IgnoreCase);
    }
    internal static bool VerifyPictures(string[] required,IEnumerable<string> names,int removes,bool unsafeExtra)
    {
        if (unsafeExtra || required==null || required.Length<1 || required.Length>4 ||
            required.Length!=removes || required.Distinct().Count()!=required.Length) return false;
        return required.SequenceEqual(names,StringComparer.Ordinal);
    }
    static bool MatchesPictures(AutomationElement doc, View v, Input op)
    {
        bool unused=false;
        return MatchesPictures(doc,v,op,ref unused);
    }
    static bool MatchesPictures(AutomationElement doc, View v, Input op,ref bool sawPreview)
    {
        if (op.plain || !v.taskMode || v.busy || op.pictures==null || op.chat!=Chat(doc)) return false;
        var required=op.pictures.Select(p=>Path.GetFileName(p)).ToArray();
        var evidence=new List<string>();
        int removes=0;
        var composer=Composer(v);
        if (composer==null) return false;
        // Chromium can expose loading indicators and tiles as panes or
        // custom elements. Restrict the scan to the verified composer.
        foreach (var item in Under(composer,client.CreateTrueCondition(),AutomationElementIdentifiers.NameProperty,
                    AutomationElementIdentifiers.ClassNameProperty,AutomationElementIdentifiers.ControlTypeProperty))
        {
            string name=item.CachedName??"", cls=item.CachedClassName??"";
            // Loaded image tiles expose the full filename in UIA's
            // FullDescription. Their Name can be empty or clipped.
            if (cls.Split(' ').Contains("file-preview-container")) {
                sawPreview=true;
                string description=item.GetCurrentPropertyValue(30159) as string;
                evidence.Add(String.IsNullOrEmpty(description) ? name : description);
            }
            if (Regex.IsMatch(cls,@"(?:^|\s)(mention-chip|upload-error|file-upload-error|uploading|gem-attachment-loading-error|gem-attachment-loading)(?:\s|$)") ||
                Regex.IsMatch(name,@"^(取消上传|Cancel upload|Upload failed|上传失败)(\s|$|[：:])",RegexOptions.IgnoreCase))
                return false;
            if (item.CachedControlType==ControlType.Button.Id && ImageAction(name)) removes++;
        }
        return VerifyPictures(required,evidence,removes,HasInlineExtras(v));
    }

    static void OpenPicker(Input op,IntPtr window)
    {
        AutomationElement doc;
        var view=CheckedView(op,window,out doc);
        VerifyMode(doc,op);
        if (view.draft || HasExtras(doc,view) || Picker(window)!=IntPtr.Zero) throw new Exception(UploadFailed);
        var buttons=Under(doc,Is(ControlType.Button)).Where(b=>b.CurrentIsEnabled!=0 &&
            new[]{"上传和工具","上傳和工具","上傳與工具","Uploads and tools","Upload and tools",
                  "添加文件","新增檔案","Add files","Open upload file menu"}.Contains(b.CurrentName)).Take(2).ToArray();
        if (buttons.Length!=1) throw new Exception(UploadFailed);
        var toggle=buttons[0].GetCurrentPattern(ExpandCollapsePattern.Pattern.Id) as UI.IUIAutomationExpandCollapsePattern;
        if (toggle==null || (int)toggle.CurrentExpandCollapseState!=0) throw new Exception(UploadFailed);
        draftEditAttempted=true;
        Thread.Sleep(400);
        background.EnsureBackground();
        if (GetForegroundWindow()!=window) throw new Exception(UploadFocus);
        toggle.Expand();
        bool invoked=false;
        try
        {
            for (int i=0;i<18;i++)
            {
                Thread.Sleep(150);
                view=CheckedView(op,window,out doc);
                if (view.draft) throw new Exception(UploadFailed);
                if ((int)toggle.CurrentExpandCollapseState!=1) {
                    if (i==3 || i==9) {
                        background.Refresh();
                        view=CheckedView(op,window,out doc);
                        if (view.draft) throw new Exception(UploadFailed);
                        if ((int)toggle.CurrentExpandCollapseState==0) toggle.Expand();
                    }
                    continue;
                }
                var choices=Under(doc,Is(ControlType.MenuItem)).Where(b=>b.CurrentIsEnabled!=0 &&
                    Regex.IsMatch(b.CurrentName??"", @"^(上传文件|上傳檔案|Upload files)(?:$|[.。·,，\s])",
                        RegexOptions.IgnoreCase)).Take(2).ToArray();
                if (choices.Length==0) continue;
                if (choices.Length!=1 || Picker(window)!=IntPtr.Zero) throw new Exception(UploadFailed);
                Thread.Sleep(320);
                VerifyMode(doc,op);
                var select=choices[0].GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
                if (select==null || Chat(doc)!=op.chat) throw new Exception(UploadFailed);
                if (GetForegroundWindow()!=window) throw new Exception(UploadFocus);
                invoked=true;
                try { select.Invoke(); }
                catch (Exception e) { if (!Stale(e)) throw; } // Only look for the resulting dialog.
                return;
            }
            throw new Exception(UploadFailed);
        }
        finally
        {
            if (!invoked && (int)toggle.CurrentExpandCollapseState==1) toggle.Collapse();
        }
    }
    static void SelectPictures(Input op,IntPtr window)
    {
        IntPtr previousEdit=IntPtr.Zero;
        for (int i=0;i<40;i++)
        {
            Thread.Sleep(145);
            IntPtr handle=Picker(window);
            if (handle==IntPtr.Zero) {
                if (i==5 || i==17) background.Refresh();
                continue;
            }
            // The broker exposes standard file dialog controls as UIA panes.
            // Resolve the edit only beneath the known File name combo box.
            IntPtr combo=GetDlgItem(handle,1148),open=GetDlgItem(handle,1);
            if (combo==IntPtr.Zero || open==IntPtr.Zero || IsWindowEnabled(window) || !IsWindowEnabled(handle)) continue;
            var inner=FindWindowEx(combo,IntPtr.Zero,"ComboBox",null);
            if (inner==IntPtr.Zero) continue;
            var edit=FindWindowEx(inner,IntPtr.Zero,"Edit",null);
            if (edit==IntPtr.Zero || !IsWindowEnabled(edit)) continue;
            // The broker may recreate the combo during initialization. Wait
            // for a stable edit belonging to this modal, regardless of which
            // top-level window Windows reports as foreground during the handoff.
            if (previousEdit!=edit) { previousEdit=edit; continue; }
            if (ClassOf(combo)!="ComboBoxEx32" || ClassOf(open)!="Button" ||
                !Regex.IsMatch(ControlText(open).Replace("&",""),@"^(打开|開啟|Open)(?:$|\(|（)",RegexOptions.IgnoreCase) ||
                ControlText(edit)!="" || Picker(window)!=handle)
                throw new Exception(UploadFailed);
            string files=op.pictures.Length==1 ? op.pictures[0] :
                String.Join(" ",op.pictures.Select(p=>"\""+p+"\""));
            IntPtr rc;
            if (SendMessageTimeout(edit,12,IntPtr.Zero,files,2,1500,out rc)==IntPtr.Zero || rc==IntPtr.Zero)
                throw new Exception(UploadFailed);
            for (int n=0;n<12;n++)
            {
                Thread.Sleep(110);
                if (Picker(window)!=handle || ControlText(edit)!=files) throw new Exception(UploadPicker);
                if (IsWindowEnabled(open)) break;
            }
            // While the native dialog is modal, access the original document by
            // its owner handle, never a second application's active window.
            var doc=Under(client.ElementFromHandle(window),Is(ControlType.Document)).Single(d=>Chat(d)==op.chat);
            var view=new View(doc);
            if (view.busy || view.last!=op.after || view.draft || !view.taskMode || Temporary(doc) ||
                Picker(window)!=handle || IsWindowEnabled(window) || ControlText(edit)!=files || !IsWindowEnabled(open) ||
                GetDlgItem(handle,1)!=open || GetDlgItem(handle,1148)!=combo ||
                FindWindowEx(combo,IntPtr.Zero,"ComboBox",null)!=inner || FindWindowEx(inner,IntPtr.Zero,"Edit",null)!=edit)
                throw new Exception(UploadFailed);
            // A timeout can also mean the broker is busy accepting the files.
            // Never repeat Open. Observe the original window for the result.
            SendMessageTimeout(open,245,IntPtr.Zero,(string)null,2,2000,out rc);
            return;
        }
        throw new Exception(UploadPicker);
    }
    // Opening the files and writing the prompt are each single-shot actions.
    // In between, the broker can disappear before Chromium rebuilds its
    // document, editor or preview tiles. Only retry read-only observations.
    internal static bool AwaitPictures(Func<bool> ready,Action<int> wait)
    {
        var timer=System.Diagnostics.Stopwatch.StartNew();
        int consecutive=0;
        for (int i=0;i<80 && timer.ElapsedMilliseconds<22000;i++)
        {
            wait(250);
            try
            {
                if (ready()) {
                    if (++consecutive==2) return true;
                    continue;
                }
            }
            catch (Exception e) { if (!Stale(e) && !(e is COMException)) throw; }
            consecutive=0;
        }
        return false;
    }
    static void UploadAndSubmit(Input op,IntPtr window)
    {
        var locked=new List<FileStream>();
        string problem=UploadCopy;
        try
        {
            if (op.plain || op.preserveDraft || (String.IsNullOrEmpty(op.after) && op.chat!=Home(op.chat)) || op.digests==null ||
                op.pictures.Length<1 || op.pictures.Length>4 || op.pictures.Length!=op.digests.Length ||
                !Regex.IsMatch(op.body,@"^\[GCX/[a-f0-9]{16}\] ")) throw new Exception(UploadFailed);
            for (int n=0;n<op.pictures.Length;n++)
            {
                string path=op.pictures[n], folder=Path.GetDirectoryName(path);
                if (Path.GetFullPath(path)!=path ||
                    !String.Equals(Path.GetDirectoryName(folder),Path.GetTempPath().TrimEnd('\\'),StringComparison.OrdinalIgnoreCase) ||
                    !Regex.IsMatch(Path.GetFileName(folder),@"^gcx-images-[a-z0-9_]+$") ||
                    !Regex.IsMatch(Path.GetFileName(path),@"^g[a-f0-9]{12}[1-4]\.jpg$") ||
                    (File.GetAttributes(folder)&FileAttributes.ReparsePoint)!=0 ||
                    (File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0) throw new Exception(UploadFailed);
                var file=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read);
                locked.Add(file);
                using (var sha=SHA256.Create())
                    if (file.Length<1 || file.Length>16*1024*1024 ||
                        BitConverter.ToString(sha.ComputeHash(file)).Replace("-","").ToLowerInvariant()!=op.digests[n])
                        throw new Exception(UploadFailed);
            }
            problem=UploadMenu;
            OpenPicker(op,window);
            problem=UploadPicker;
            SelectPictures(op,window);
            bool sawPreview=false;
            if (!AwaitPictures(delegate
            {
                if (Picker(window)!=IntPtr.Zero || !IsWindowEnabled(window)) return false;
                problem=UploadMissing;
                AutomationElement doc;
                var v=CheckedView(op,window,out doc,settling:true);
                if (v==null || !v.taskMode || CurrentModel(doc)!=op.model) return false;
                bool match=MatchesPictures(doc,v,op,ref sawPreview);
                if (sawPreview) problem=UploadFailed;
                return match && BlankWithPictures(doc,v);
            },Thread.Sleep)) throw new Exception(problem);
            problem=UploadDraft;
            Submit(op,window,null);
            TrackPictureReply(window);
        }
        catch (Exception e)
        {
            if (sendAttempted || e.Message==UploadFocus) throw;
            // Keep local paths, draft contents and native exceptions private.
            throw new Exception(problem);
        }
        finally { foreach(var file in locked) file.Dispose(); }
    }
}
