// Drafts never cross the controller pipe. Keep a recoverable copy protected
// by the signed-in Windows user until the original text is back in Gemini.
using System;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Automation;
using UI = NativeUI;
using AutomationElement = NativeUI.IUIAutomationElement;

partial class GeminiWindow
{
    const string DraftChanged="Gemini's draft changed or contains attachments. Nothing was sent.";
    const string DraftNotSafe="Could not preserve the Gemini draft. Nothing was sent.";

    static string Digest(string text)
    {
        using (var hash=SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(text))).Replace("-","");
    }
    static string DraftPath(string chat)
    {
        var folder=Environment.GetEnvironmentVariable("GCX_HOME");
        if (String.IsNullOrEmpty(folder))
            folder=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"GCX");
        return Path.Combine(folder,"drafts",Digest(chat)+".bin");
    }
    static string[] SavedDraft(string chat)
    {
        var bytes=ProtectedData.Unprotect(File.ReadAllBytes(DraftPath(chat)),Encoding.UTF8.GetBytes(chat),
            DataProtectionScope.CurrentUser);
        var fields=Json.Deserialize<string[]>(Encoding.UTF8.GetString(bytes));
        if (fields.Length!=3 || String.IsNullOrEmpty(fields[0]) || String.IsNullOrEmpty(fields[2]))
            throw new InvalidDataException(DraftNotSafe);
        return fields;
    }
    static void SaveDraft(string chat,string after,string body,string original)
    {
        var path=DraftPath(chat);
        // A navigation backup is valid for the original turn only. It must
        // never be applied to a later prompt, even if its text is identical.
        var fields=new[]{after,body==null ? "" : Digest(body),original};
        var data=ProtectedData.Protect(Encoding.UTF8.GetBytes(Json.Serialize(fields)),
            Encoding.UTF8.GetBytes(chat),DataProtectionScope.CurrentUser);
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        using (var stream=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None))
        {
            stream.Write(data,0,data.Length);
            stream.Flush(true);
        }
        if (!SavedDraft(chat).SequenceEqual(fields)) throw new IOException(DraftNotSafe);
    }
    internal static bool SimpleDraft(string text)
    {
        return !String.IsNullOrWhiteSpace(text) && text.Length<=12000 &&
            !Regex.IsMatch(text,@"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffc]") &&
            !text.EndsWith("\n",StringComparison.Ordinal) && !text.EndsWith("\r",StringComparison.Ordinal);
    }
    static AutomationElement Composer(View v)
    {
        var walker=client.RawViewWalker;
        var item=v.editor;
        for (int i=0;i<12;i++)
        {
            item=walker.GetParentElement(item);
            if (item==null || item.CurrentControlType==ControlType.Document.Id) break;
            if ((item.CurrentClassName??"").Split(' ').Contains("text-input-field"))
                return item;
        }
        return null;
    }
    static bool HasInlineExtras(View v)
    {
        var extra=client.CreateOrCondition(Is(ControlType.Image),
            client.CreateOrCondition(Is(ControlType.Button),Is(ControlType.Hyperlink)));
        return Under(v.editor,extra).Any();
    }
    static bool HasExtras(AutomationElement doc,View v)
    {
        if (HasInlineExtras(v)) return true;
        // Upload chips and file removal buttons can sit outside the editor.
        var controls=client.CreateOrCondition(Is(ControlType.Group),Is(ControlType.Button));
        var composer=Composer(v);
        if (composer!=null && (composer.CurrentClassName??"").Split(' ').Contains("with-file-preview")) return true;
        foreach (var item in Under(composer??doc,controls,AutomationElementIdentifiers.NameProperty,
                                     AutomationElementIdentifiers.ClassNameProperty))
        {
            if (Regex.IsMatch(item.CachedClassName??"",
                @"\b(attachment-chip|file-chip|upload-chip|upload-preview|file-preview-chip|file-preview-container|gem-attachment-tile|attached-file|remove-attachment|mention-chip)\b"))
                return true;
            var label=item.CachedName??"";
            if (label.Length<240 && Regex.IsMatch(label,
                @"^(移除|移除附件|移除文件|移除图片|移除檔案|移除圖片|删除附件|删除图片|取消上传|Remove|Remove (file|attachment|image)|Cancel upload)(\s|$|[：:])",
                RegexOptions.IgnoreCase)) return true;
        }
        return false;
    }
    // A saved draft can literally be "接着提问". The same UIA value on a
    // blank editor is not proof that Gemini restored the user's input.
    internal static bool DraftMatches(string expected,string value,bool canSend,string editorClass)
    {
        return canSend && !BlankEditor(editorClass) && value.TrimEnd('\r','\n')==expected;
    }
    static bool CanPreserve(AutomationElement doc,View v)
    {
        return v.draft && !v.busy && !v.taskMode && v.query!=null &&
            !String.IsNullOrEmpty(v.last) && v.chat!=Home(v.chat) && SimpleDraft(v.editorText) &&
            DraftMatches(v.editorText,ValueOf(v.editor),v.send!=null,v.editor.CurrentClassName) && !HasExtras(doc,v);
    }
    // Only GCX's complete task envelope, never a user prompt or a connection
    // probe. A mere prefix, a matching length or a normalized match is unsafe.
    internal static bool OwnTaskDraft(string expected,string actual,string after,string last,
                                      bool task,bool busy,bool temporary,bool extras)
    {
        return task && !busy && !temporary && !extras && !String.IsNullOrEmpty(after) &&
            after==last && !String.IsNullOrEmpty(expected) && expected.Length<=12500 &&
            Regex.IsMatch(expected,@"^\[GCX/[0-9a-f]{16}\] 你是本地项目的规划和验收者。") &&
            actual==expected;
    }
    static bool MatchesTaskDraft(Input op,AutomationElement doc,View v)
    {
        return !op.plain && !op.preserveDraft && op.chat==v.chat && v.chat!=Home(v.chat) &&
            v.draft && v.stopCount==0 && v.query!=null && v.answer!=null &&
            OwnTaskDraft(op.body,v.editorText,op.after,v.last,v.taskMode,v.busy,Temporary(doc),HasExtras(doc,v)) &&
            ValueOf(v.editor).TrimEnd('\r','\n')==op.body && Chat(doc)==op.chat;
    }
    // GCX stores the full generated request before filling the editor. Only
    // undo that exact fill, on the same idle task turn, without moving the
    // window, invoking Send, or touching an editor the user has taken over.
    static bool ReleaseTaskDraft(Input op)
    {
        var hwnd=Windows().Single();
        if (sendAttempted || GetForegroundWindow()==hwnd || client.AutoSetFocus!=0) return false;
        var doc=Document();
        var v=new View(doc);
        if (!MatchesTaskDraft(op,doc,v) || v.editor.CurrentHasKeyboardFocus!=0) return false;
        // A minimized Gemini window can expose a writable UIA node while its
        // renderer ignores SetValue. Stage the already verified window out of
        // the way without activating it, then reacquire all live controls.
        background=BackgroundWindow.Prepare(hwnd);
        background.EnsureBackground();
        doc=Document();
        v=new View(doc);
        if (!MatchesTaskDraft(op,doc,v) || v.editor.CurrentHasKeyboardFocus!=0) return false;
        var edit=v.editor.GetCurrentPattern(ValuePattern.Pattern.Id) as UI.IUIAutomationValuePattern;
        if (edit==null || edit.CurrentIsReadOnly!=0 || v.editor.CurrentIsEnabled==0 ||
            Windows().Single()!=hwnd || GetForegroundWindow()==hwnd || Chat(doc)!=op.chat ||
            v.editor.CurrentHasKeyboardFocus!=0 || ValueOf(v.editor).TrimEnd('\r','\n')!=op.body)
            return false;
        edit.SetValue("");
        for (int i=0;i<8;i++)
        {
            Thread.Sleep(120);
            doc=Document();
            v=new View(doc);
            if (v.chat!=op.chat || v.last!=op.after || v.busy || !v.taskMode || Windows().Single()!=hwnd)
                return false;
            if (!v.draft || (v.editorText!=op.body && !HasDraft(v.editorText,false,true))) return true;
            if (v.editorText!=op.body && HasDraft(v.editorText,false,true)) break;
        }
        return false;
    }
    static void SetEditor(AutomationElement doc,View v,string expected,string text)
    {
        var edit=v.editor.GetCurrentPattern(ValuePattern.Pattern.Id) as UI.IUIAutomationValuePattern;
        if (edit==null || edit.CurrentIsReadOnly!=0 || v.editor.CurrentIsEnabled==0 ||
            client.AutoSetFocus!=0 || Chat(doc)!=v.chat || !EditorUnchanged(v,expected))
            throw new Exception(DraftChanged);
        background.EnsureBackground();
        edit.SetValue(text);
    }
    static void ParkDraft(Input op,IntPtr hwnd,string original,bool replace)
    {
        AutomationElement doc;
        var v=CheckedView(op,hwnd,out doc);
        if (v.editorText!=original || !CanPreserve(doc,v)) throw new Exception(DraftChanged);
        try { SaveDraft(op.chat,op.after,op.op=="send" ? op.body : null,original); }
        catch { throw new Exception(DraftNotSafe); }
        if (replace) return;
        SetEditor(doc,v,original,"");
        for (int i=0;i<10;i++)
        {
            if (i==2 || i==6) background.Refresh();
            Thread.Sleep(120);
            v=CheckedView(op,hwnd,out doc);
            if (!v.draft && !HasExtras(doc,v)) return;
            if (v.editorText!="" && v.editorText!=original && HasDraft(v.editorText,false,false)) break;
        }
        throw new Exception(DraftChanged);
    }
    // Only the writer can undo a prompt, and only before the send boundary.
    // A separate process recovering an old backup never replaces typed text.
    static void UndoUnsentPrompt(Input op)
    {
        var saved=SavedDraft(op.chat);
        if (saved[0]!=op.after || saved[1]!=Digest(op.body)) return;
        var doc=Document();
        var v=new View(doc);
        if (v.chat!=op.chat || v.last!=op.after || v.taskMode || v.busy || Temporary(doc) ||
            v.editorText!=op.body || HasExtras(doc,v)) return;
        SetEditor(doc,v,op.body,saved[2]);
    }
    static bool DraftTurn(View v,string[] saved)
    {
        if (v.taskMode || v.query==null) return false;
        if (v.last==saved[0]) return !v.busy;
        return saved[1]!="" && MatchesPrevious(v,saved[0]) && Digest(TextOf(v.query,true))==saved[1];
    }
    static object RestoreDraft(Input op,AutomationElement doc,View v)
    {
        // This operation has no Send action. A changed draft or unrelated
        // turn leaves the encrypted copy intact for a later recovery.
        var path=DraftPath(op.chat);
        if (!op.plain || v.taskMode || Temporary(doc) || op.chat==Home(op.chat))
            return new {restored=false};
        if (!File.Exists(path)) return new {restored=true,absent=true};
        var saved=SavedDraft(op.chat);
        if (!DraftTurn(v,saved)) return new {restored=false};
        var hwnd=Windows().Single();
        background=BackgroundWindow.Prepare(hwnd,true);
        bool written=false;
        for (int i=0;i<12;i++)
        {
            if (i==3 || i==7) background.Refresh();
            if (i!=0) Thread.Sleep(150);
            doc=Document();
            v=new View(doc);
            if (v.chat!=op.chat || Windows().Single()!=hwnd || Temporary(doc) || !DraftTurn(v,saved)) break;
            if (v.editorText==saved[2] && DraftMatches(saved[2],ValueOf(v.editor),v.send!=null,v.editor.CurrentClassName)
                && Chat(doc)==op.chat)
            {
                File.Delete(path);
                return new {restored=true,absent=false};
            }
            if (written) continue;
            if (v.draft || HasExtras(doc,v)) continue;
            SetEditor(doc,v,v.editorText,saved[2]);
            written=true;
        }
        return new {restored=false};
    }
}
