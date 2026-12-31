// A single, scoped Windows UI Automation operation. No browser debugging, input
// simulation, clipboard, process injection or access to the Gemini profile.
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using UI = NativeUI;
using AutomationElement = NativeUI.IUIAutomationElement;
using Condition = NativeUI.IUIAutomationCondition;

partial class GeminiWindow
{
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static readonly Regex ChatUrl = new Regex(
        @"^https://gemini\.google\.com/(?:u/\d+/)?app(?:/[a-zA-Z0-9_-]+)?/?(?:\?[^#]*)?$");
    static readonly string[] Prompts = { "为 Gemini 输入提示", "向 Gemini 提问", "Enter a prompt for Gemini", "Ask Gemini", "輸入提示詞" };
    static readonly string[] SendNames = { "发送", "傳送", "Send", "Send message", "提交", "Submit" };
    static readonly string[] Stops = { "停止回答", "停止生成", "停止回覆", "Stop response", "Stop generating", "Stop streaming" };

    static readonly string[] CreateNames = { "发起新对话", "新对话", "新建对话", "新建聊天", "開啟新對話", "發起新對話", "新對話", "New chat", "Start a new chat" };
    static readonly string GeminiDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Google", "Gemini");
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr hwnd, int attr, out int value, int size);
    static bool Cloaked(IntPtr hwnd)
    {
        int value;
        return DwmGetWindowAttribute(hwnd,14,out value,4)==0 && value!=0;
    }
    static bool IsConsole(IntPtr hwnd)
    {
        uint pid;
        if (hwnd == IntPtr.Zero || GetWindowThreadProcessId(hwnd,out pid) == 0) return false;
        try
        {
            using (var process = Process.GetProcessById((int)pid))
                return process.ProcessName.Equals("GCX",StringComparison.OrdinalIgnoreCase)
                    && process.MainModule.FileName.StartsWith(AppDomain.CurrentDomain.BaseDirectory + "gcx-",
                                                               StringComparison.OrdinalIgnoreCase);
        }
        catch (ArgumentException) { return false; }
        catch (InvalidOperationException) { return false; }
        catch (System.ComponentModel.Win32Exception) { return false; }
    }

    // One UI Automation client owns discovery, patterns and actions.
    // A managed ValuePattern/InvokePattern can focus the target even if a
    // different COM client has disabled AutoSetFocus.
    static UI.IUIAutomation2 client;
    static BackgroundWindow background;
    // One send per worker. A failed Invoke may still have been accepted.
    static bool sendAttempted, promptWritten, draftEditAttempted;
    internal static UI.IUIAutomation2 BackgroundClient()
    {
        var automation = (UI.IUIAutomation2)new UI.CUIAutomation8();
        automation.AutoSetFocus = 0;
        if (automation.AutoSetFocus != 0)
            throw new Exception("Gemini could not open in the background. Nothing was sent.");
        return automation;
    }
    static string ValueOf(AutomationElement element)
    {
        var value = element.GetCurrentPattern(ValuePattern.Pattern.Id) as UI.IUIAutomationValuePattern;
        return value == null ? "" : value.CurrentValue ?? "";
    }
    static string Chat(AutomationElement element)
    {
        string url = ValueOf(element);
        if (!ChatUrl.IsMatch(url)) return "";
        // The Windows app adds/removes ?pli=1 between launches. A chat is
        // identified by its exact origin, account route and conversation path.
        return url.Split('?')[0].TrimEnd('/');
    }
    // Chromium exposes a trailing paragraph break on rich text boxes.
    static string EditorText(AutomationElement editor)
    {
        return ValueOf(editor).TrimEnd('\r','\n','\u200b','\ufeff').Replace('\u00a0',' ');
    }
    static Condition Is(ControlType kind)
    {
        return client.CreatePropertyCondition(AutomationElementIdentifiers.ControlTypeProperty.Id,kind.Id);
    }
    static IEnumerable<AutomationElement> Under(AutomationElement root, Condition cond,
                                                params AutomationProperty[] snapshot)
    {
        // Batch only the properties used in this scan. Never carry nodes or
        // values across observations, and always recheck live send controls.
        UI.IUIAutomationElementArray items;
        if (snapshot.Length==0) items=root.FindAll(UI.TreeScope.TreeScope_Descendants,cond);
        else
        {
            var request=client.CreateCacheRequest();
            foreach (var prop in snapshot) request.AddProperty(prop.Id);
            items=root.FindAllBuildCache(UI.TreeScope.TreeScope_Descendants,cond,request);
        }
        if (items == null) yield break;
        int count=items.Length;
        for (int i=0; i<count; i++) yield return items.GetElement(i);
    }
    static List<IntPtr> Windows()
    {
        var windows = new List<IntPtr>();
        foreach (var p in Process.GetProcessesByName("Gemini"))
        using (p)
        {
            IntPtr hwnd = p.MainWindowHandle;
            if (hwnd == IntPtr.Zero) continue;
            var path = p.MainModule.FileName;
            if (path.StartsWith(GeminiDir + "\\", StringComparison.OrdinalIgnoreCase)
                && Path.GetFileName(path).Equals("Gemini.exe", StringComparison.OrdinalIgnoreCase))
                windows.Add(hwnd);
        }
        if (windows.Count > 1) throw new Exception("请只打开一个 Gemini 主窗口，再试一次。");
        return windows;
    }
    // A passive check for setup. Never launch, navigate, read conversation
    // content or return account URLs. An editor is not a verified binding.
    static object SetupStatus()
    {
        var windows = Windows();
        if (windows.Count == 0) return new { state = "closed" };
        var win = client.ElementFromHandle(windows.Single());
        var docs = Under(win, Is(ControlType.Document)).ToArray();
        if (docs.Any(d => ValueOf(d).StartsWith("https://accounts.google.com/", StringComparison.OrdinalIgnoreCase)))
            return new { state = "login" };
        var chats = docs.Where(d => Chat(d) != "").ToArray();
        if (chats.Length != 1) return new { state = "unknown" };
        var controls = client.CreateOrCondition(Is(ControlType.Button), Is(ControlType.Hyperlink));
        foreach (var item in Under(chats[0], controls, AutomationElementIdentifiers.NameProperty))
            if (Regex.IsMatch((item.CachedName ?? "").Trim(), @"^(Sign in|Log in|登录|登入)$", RegexOptions.IgnoreCase))
                return new { state = "login" };
        bool editor = Under(chats[0], Is(ControlType.Edit), AutomationElementIdentifiers.NameProperty)
            .Count(item => Prompts.Any(prompt => (item.CachedName ?? "").IndexOf(prompt, StringComparison.OrdinalIgnoreCase) >= 0)) == 1;
        return new { state = editor ? "available" : "unknown" };
    }
    static object OpenDesktop()
    {
        var windows = Windows();
        if (windows.Count == 0)
        {
            string launcher = Path.Combine(GeminiDir, "Gemini.exe");
            if (!File.Exists(launcher)) throw new Exception("Gemini Desktop was not found. Install it or open the desktop app first.");
            using (Process.Start(new ProcessStartInfo(launcher) {
                WorkingDirectory=GeminiDir, UseShellExecute=false,
                WindowStyle=ProcessWindowStyle.Minimized
            })) {}
            return new { launched = true };
        }
        return new { launched = false };
    }
    // The app's own title bar may be the only document on a cold launch.
    internal static bool EmptyShell(IEnumerable<string> urls)
    {
        return urls.All(url=>url=="app://bundle/src/top_bar/top_bar.html" || url=="about:blank");
    }
    // A minimized or covered Chromium window can suspend before the first
    // conversation is painted. Only refresh an empty shell. Never navigate, type,
    // or disturb an active window, an existing conversation or a login page.
    static object WarmStart()
    {
        var handles=Windows();
        if (handles.Count!=1) return new { restored=false };
        var hwnd=handles[0];
        if (GetForegroundWindow()==hwnd || Cloaked(hwnd))
            return new { restored=false };
        var win=client.ElementFromHandle(hwnd);
        if (!EmptyShell(Under(win,Is(ControlType.Document)).Select(ValueOf)) ||
            GetForegroundWindow()==hwnd || Windows().Single()!=hwnd)
            return new { restored=false };
        using (var guard=BackgroundWindow.Prepare(hwnd,true))
        {
            if (!guard.Active) return new { restored=false };
            for (int i=0;i<20;i++)
            {
                guard.EnsureBackground();
                if (!EmptyShell(Under(win,Is(ControlType.Document)).Select(ValueOf))) break;
                if (i==5 || i==13) guard.Refresh();
                else Thread.Sleep(250);
            }
            return new { restored=true };
        }
    }
    // After a native file dialog closes Chromium can momentarily expose
    // neither the chat document nor its editor.
    sealed class MissingView : Exception
    {
        public MissingView(string message) : base(message) {}
    }
    static AutomationElement Document(bool inspect=false)
    {
        var docs = new List<AutomationElement>();
        bool usage=false;
        foreach (IntPtr hwnd in Windows())
        {
            var win = client.ElementFromHandle(hwnd);
            foreach (var d in Under(win, Is(ControlType.Document)))
            {
                string url=ValueOf(d);
                if (ChatUrl.IsMatch(url)) docs.Add(d);
                else if (inspect && UsagePage(url) && UsageValues(d,true)!=null) usage=true;
            }
        }
        if (docs.Count==0 && usage)
            throw new Exception("Gemini is showing usage limits. Switch back to the conversation and try again.");
        if (docs.Count != 1)
        {
            string detail="请只打开一个 Gemini 主窗口并进入任务页。发现可用对话数 " + docs.Count;
            if (docs.Count==0) throw new MissingView(detail);
            throw new Exception(detail);
        }
        return docs[0];
    }
    static string Home(string chat)
    {
        int end = chat.IndexOf("/app", StringComparison.Ordinal);
        return end < 0 ? "" : chat.Substring(0, end + 4);
    }
    // Only a unique, enabled Gemini navigation link for the same account is valid.
    // Never follow a link in a prompt or model response, or simulate key presses.
    static AutomationElement NavigationLink(AutomationElement doc, string chat, string target = null)
    {
        if (target != null && (!ChatUrl.IsMatch(target) || target.Contains("?") ||
            target == Home(chat) || target == chat || Home(target) != Home(chat))) return null;
        AutomationElement match = null;
        var tree = client.ControlViewWalker;
        foreach (var a in Under(doc, Is(ControlType.Hyperlink)))
        {
            if (target == null && !CreateNames.Contains((a.CurrentName ?? "").Trim())) continue;
            if (a.CurrentIsEnabled==0 || Chat(a) != (target ?? Home(chat))) continue;
            var parent = tree.GetParentElement(a);
            while (parent != null && client.CompareElements(parent, doc)==0)
            {
                string id = parent.CurrentAutomationId ?? "";
                if (id.StartsWith("user-query-") || id.StartsWith("model-response-")) break;
                parent = tree.GetParentElement(parent);
            }
            if (parent == null || client.CompareElements(parent, doc)==0) continue;
            if (match != null) return null;
            match = a;
        }
        return match;
    }
    static bool Temporary(AutomationElement doc)
    {
        if (Regex.IsMatch(ValueOf(doc), @"[?&](?:temporary(?:_?chat)?=(?:1|true)|mode=temporary)(?:&|$)",RegexOptions.IgnoreCase))
            return true;
        foreach (var button in Under(doc, Is(ControlType.Button),AutomationElementIdentifiers.NameProperty))
        {
            var name = button.CachedName ?? "";
            if (!Regex.IsMatch(name, "临时对话|临时聊天|臨時對話|Temporary chat", RegexOptions.IgnoreCase)) continue;
            var toggle = button.GetCurrentPattern(TogglePattern.Pattern.Id) as UI.IUIAutomationTogglePattern;
            if (Regex.IsMatch(name, "退出|关闭|結束|離開|Turn off|Exit",RegexOptions.IgnoreCase) ||
                (toggle != null && toggle.CurrentToggleState == UI.ToggleState.ToggleState_On)) return true;
        }
        return false;
    }
    static readonly Regex Speaker = new Regex(
        @"^\s*(?:你说|您说|你說|您說|You said)(?:\s+|[：:]\s*)([\s\S]+)$",RegexOptions.IgnoreCase);

    static string TextOf(AutomationElement group, bool isUser)
    {
        if (group == null) return "";
        var parts = new List<string>();
        string headingText = "";
        foreach (var e in Under(group, Is(ControlType.Text),AutomationElementIdentifiers.NameProperty,
                                AutomationElementIdentifiers.LocalizedControlTypeProperty))
        {
            var name = e.CachedName ?? "";
            if (isUser)
            {
                var kind = e.CachedLocalizedControlType;
                if (kind == "标题" || kind == "標題" || kind == "heading")
                {
                    // Gemini 1.29 can expose the whole prompt only in a heading
                    // named "你说 …". Other layouts duplicate it as body text.
                    var speaker = Speaker.Match(name);
                    if (speaker.Success) headingText = speaker.Groups[1].Value.Trim();
                    continue;
                }
            }
            if (name.Length > 0) parts.Add(name);
        }
        var body = String.Join("\n",parts).Trim();
        return body.Length > 0 ? body : headingText;
    }
    // Chromium splits a paragraph into separate text nodes for every change
    // of emphasis. RawView preserves block boundaries and nested list items.
    // Build one cache for the answer, never a COM round trip per word.
    static string ChatText(AutomationElement answer)
    {
        if (answer==null) return "";
        try
        {
            var request=client.CreateCacheRequest();
            request.TreeScope=UI.TreeScope.TreeScope_Subtree;
            request.TreeFilter=client.RawViewCondition;
            const int AriaRoleProperty=30101;
            request.AddProperty(AriaRoleProperty);
            request.AddProperty(AutomationElementIdentifiers.NameProperty.Id);
            request.AddProperty(AutomationElementIdentifiers.ControlTypeProperty.Id);
            request.AddProperty(AutomationElementIdentifiers.ClassNameProperty.Id);
            var root=answer.BuildUpdatedCache(request);
            var text=ChatNode(root,0,0,false).Trim();
            if (text.Length>0) return text;
        }
        catch (COMException) { /* A renderer update can invalidate a cache. */ }
        catch (InvalidOperationException) { /* Fall back to the text-only reader. */ }
        return TextOf(answer,false);
    }

    static string ChatNode(AutomationElement node, int depth, int level, bool inCode)
    {
        if (depth>64) throw new InvalidOperationException("Gemini answer nesting limit reached.");
        string role=node.CachedAriaRole??"", classes=node.CachedClassName??"";
        if (node.CachedControlType==ControlType.Button.Id || role=="button" ||
            classes.Contains("elicitations-container") || classes.Contains("hide-from-message-actions"))
            return "";
        bool item=role=="listitem", list=role=="list", heading=role=="heading";
        bool table=role=="table" || role=="grid", row=role=="row";
        bool code=!inCode && (classes.Split(' ').Contains("code-block") || role=="code" && depth==1);
        var children=node.GetCachedChildren();
        int count=children==null ? 0 : children.Length;
        var body=new StringBuilder();
        if (count==0 && (node.CachedControlType==ControlType.Text.Id || role=="link"))
            body.Append(node.CachedName);
        for(int i=0;i<count;i++)
        {
            var child=children.GetElement(i);
            var part=ChatNode(child,depth+1,level+(item?1:0),code||inCode);
            if (row && !inCode)
            {
                // Keep empty cells and literal pipes distinct from separators.
                body.Append("| ").Append(part.Trim().Replace("\n"," ").Replace("|","\\|")).Append(" ");
                continue;
            }
            if (part.Length==0) continue;
            if (body.Length>0 && !inCode && !code)
            {
                if (list || table || role=="rowgroup") body.Append("\n");
                else if (child.CachedAriaRole=="list") body.Append(item ? "\n" : "\n\n");
                else if ((depth==0 && child.CachedControlType!=ControlType.Text.Id) || child.CachedAriaRole=="heading")
                    body.Append("\n\n");
            }
            body.Append(part);
        }
        var text=body.ToString();
        if (text.Length==0 || inCode) return text;
        if (row) return text+"|";
        if (table && text.StartsWith("|"))
        {
            var lines=text.Split('\n');
            int columns=Regex.Matches(lines[0],@"(?<!\\)\|").Count-1;
            if (columns>1) return lines[0]+"\n|"+String.Concat(Enumerable.Repeat(" --- |",columns))+
                "\n"+String.Join("\n",lines.Skip(1));
        }
        if (depth==0) return Regex.Replace(text,@"[ \t]+(?=\r?\n\r?\n)","");
        if (heading) return "### "+text.Trim();
        if (item) return new string(' ',Math.Min(level,12)*2)+"- "+text.Trim();
        if (code) return "~~~\n"+text.TrimEnd('\r','\n')+"\n~~~";
        if (role=="code" && !text.Contains("\n") && !text.Contains("~") && !text.Contains("\x60"))
            return "\x60"+text+"\x60";
        return text;
    }

    public class Input
    {
        public string op {get;set;}
        public string chat {get;set;}
        public string target {get;set;}
        public string after {get;set;}
        public string previousId {get;set;}
        public string queryId {get;set;}
        public int imageIndex {get;set;}
        public string[] pictures {get;set;}
        public string[] digests {get;set;}
        public string body {get;set;}
        public string model {get;set;}
        public bool plain {get;set;}
        public bool work {get;set;}
        public bool idleHome {get;set;}
        public bool preserveDraft {get;set;}
        public bool reuseReport {get;set;}
    }
    // Report only explicit progress labels. Never interpret the prompt,
    // answer text, suggestions or expandable reasoning content as tool use.
    static string PublicActivity(string label)
    {
        switch ((label??"").Trim().TrimEnd('.','…').ToLowerInvariant())
        {
            case "thinking": case "reasoning": case "思考中": case "正在思考": return "thinking";
            case "searching the web": case "searching google": case "正在搜索网页":
            case "正在搜索网络": case "正在使用 google 搜索": return "search";
            case "generating an image": case "generating image": case "creating an image":
            case "正在生成图片": case "正在生成图像": case "正在创建图片": return "image";
            case "running code": case "executing code": case "正在运行代码": case "正在执行代码": return "code";
            case "analyzing files": case "analyzing file": case "正在分析文件": return "file";
            default: return "";
        }
    }
    // An image-only turn has no model-response node. Its ID must remain the
    // same when it becomes the previous turn, even while a follow-up is busy.
    internal static string ReplyId(string queryId,string answerId,Func<bool> imageReady)
    {
        if (!String.IsNullOrEmpty(answerId)) return answerId;
        if (String.IsNullOrEmpty(queryId) || queryId.EndsWith("-undefined") || !imageReady()) return "";
        return "generated-"+queryId;
    }

    // The accessibility tree can publish the new question while the old,
    // complete JSON is still attached to it. A repaint is safe for the exact
    // observed frame. It does not establish that the answer can be consumed.
    internal static bool MatchesTaskFrame(string body,string question,bool busy,string after,string last,
                                           string requestedQuery,string queryId)
    {
        if (String.IsNullOrEmpty(body) || body!=question ||
            (!String.IsNullOrEmpty(requestedQuery) && requestedQuery!=queryId))
            return false;
        // The one-time connection probe has no previous response cursor.
        // Repaint only its own busy question, with a stable query identity.
        if (Regex.IsMatch(body,@"^GCX 连接测试，请只回复 READY [0-9a-f]{16}\z"))
            return busy && after==null && !String.IsNullOrEmpty(requestedQuery) &&
                   !requestedQuery.EndsWith("-undefined",StringComparison.Ordinal);
        if (!Regex.IsMatch(body,@"^\[GCX/[0-9a-f]{16}\]\s+\S")) return false;
        if (after==null) return busy;
        return after==last && (busy || !String.IsNullOrEmpty(last));
    }
    class View
    {
        public string chat, title, last, queryId, editorText, previousId="";
        public string activity="";
        public readonly List<AutomationElement> images=new List<AutomationElement>();
        public AutomationElement stop;
        public int stopCount;
        public AutomationElement editor, send, answer, query, previousQuery, previousAnswer;
        public bool busy, draft, taskMode;
        public View(AutomationElement d, bool trackActivity=false)
        {
            chat = Chat(d);
            title = d.CurrentName;
            var filter=client.CreateOrCondition(Is(ControlType.Group),
                client.CreateOrCondition(Is(ControlType.Button), Is(ControlType.Edit)));
            if (trackActivity)
                filter=client.CreateOrCondition(filter,client.CreateOrCondition(Is(ControlType.ProgressBar),
                    client.CreatePropertyCondition(30101,"status")));
            var items = Under(d, filter,
                AutomationElementIdentifiers.ControlTypeProperty, AutomationElementIdentifiers.ClassNameProperty,
                AutomationElementIdentifiers.AutomationIdProperty, AutomationElementIdentifiers.NameProperty);
            last = queryId = "";
            AutomationElement previousImage=null;
            bool responseArea=false;
            foreach (var item in items)
            {
                var type = item.CachedControlType;
                var name = item.CachedName ?? "";
                // A minimized client can expose an unnamed progress bar.
                // It confirms processing, but says nothing about tool use.
                if (trackActivity && query!=null && type==ControlType.ProgressBar.Id && activity=="")
                    activity="processing";
                if (trackActivity && query!=null && name.Length>0 && name.Length<64)
                {
                    string known=PublicActivity(name);
                    if (known!="" && (type==ControlType.ProgressBar.Id || item.CurrentAriaRole=="status" ||
                            Regex.IsMatch(item.CachedClassName??"", @"\b(thinking|loading|progress|tool-status|thoughts-header)\b")))
                        activity=known;
                }
                if (type == ControlType.Group.Id)
                {
                    var id = item.CachedAutomationId ?? "";
                    if (!taskMode && IsPlanPill(item)) taskMode=true;
                    if (id.StartsWith("user-query-content-"))
                    {
                        previousQuery = query; previousAnswer = answer;
                        previousImage = images.FirstOrDefault();
                        previousId = last;
                        query = item; queryId = id;
                        images.Clear();
                        responseArea=false;
                        activity="";
                        answer = null; last = "";
                    }
                    if (id.StartsWith("model-response-message-content"))
                    {
                        answer = item; last = id;
                    }
                    if (!taskMode && query!=null)
                    {
                        string classes=" "+(item.CachedClassName??"")+" ";
                        if (classes.Contains(" response-container ")) responseArea=true;
                        if (responseArea && classes.Contains(" generated-image ")) images.Add(item);
                    }
                    continue;
                }
                if (type == ControlType.Edit.Id && Prompts.Any(x => name.IndexOf(x, StringComparison.OrdinalIgnoreCase) >= 0))
                {
                    if (editor != null) throw new Exception("有多个输入框，请只保留一个 Gemini 对话。");
                    editor = item;
                }
                if (type != ControlType.Button.Id) continue;
                if (Stops.Contains(name)) { busy=true; stop=item; stopCount++; }
                if (SendNames.Contains(name) && item.CurrentIsEnabled!=0)
                {
                    if (send != null) throw new Exception("存在多个发送按钮，已暂停。");
                    send = item;
                }
            }
            if (editor == null) throw new MissingView("未识别到 Gemini 输入框，请切回聊天页面。");
            editorText = EditorText(editor);
            if (chat==Home(chat)) taskMode=TaskSelected(d);
            draft = EditorHasDraft(editorText,send!=null,taskMode,editor.CachedClassName,
                ()=>HasExtras(d,this),()=>HasEmptyPrompt(d,this));
            // Inspect at most the two most recent cards, never the full history.
            if (!taskMode && previousQuery!=null)
                previousId=ReplyId(previousQuery.CachedAutomationId,previousId,
                    ()=>previousImage!=null && Under(previousImage,Is(ControlType.Image)).Any());
            if (!taskMode && !busy)
                last=ReplyId(queryId,last,()=>images.Count>0 && Under(images[0],Is(ControlType.Image)).Any());
            busy = busy || queryId.EndsWith("-undefined") || (query != null && last=="");
            // An active Stop control also confirms generation when the status
            // region is present but empty. A missing answer alone never does.
            if (trackActivity && query!=null && stopCount==1 && activity=="")
                activity="processing";
            if (chat == "" || chat != Chat(d)) throw new Exception("Gemini 已切换对话，稍后重试。");
        }
    }
    static readonly string[] FollowUpHints = { "接着提问","接著提問","Ask a follow-up","Ask a follow up" };
    static bool BlankEditor(string classes)
    {
        return (classes??"").Split((char[])null,StringSplitOptions.RemoveEmptyEntries).Contains("ql-blank");
    }
    static bool EditorUnchanged(View view, string expected)
    {
        // Typing the hint itself changes the blank marker without changing Value.
        return EditorText(view.editor)==expected &&
            BlankEditor(view.editor.CachedClassName)==BlankEditor(view.editor.CurrentClassName);
    }

    // A renderer can briefly drop the reply or expose a rotating hint while
    // returning from Usage or repainting a covered Gemini window. A retry is
    // allowed only before invoking anything, with the original cursor pinned.
    internal static bool WorkSourceReady(string expected, string actual, bool busy,
                                         bool draft, bool blankHint)
    {
        if (draft && !blankHint)
            throw new Exception("Gemini has an unsent draft. Save or clear the draft before reconnecting.");
        return !draft && !busy && actual==expected;
    }
    static bool PendingHint(AutomationElement doc, View v)
    {
        return v.draft && v.send==null && BlankEditor(v.editor.CachedClassName) && !HasExtras(doc,v);
    }
    static bool CheckWorkSource(Input op, AutomationElement doc, View v)
    {
        if (Temporary(doc)) throw new Exception("请关闭临时聊天模式并新建任务。");
        if (op.idleHome)
        {
            var hwnd=Windows().Single();
            if (GetForegroundWindow()==hwnd || Cloaked(hwnd) || op.chat!=Home(op.target) ||
                op.after!="" || v.last!="" || v.query!=null || v.answer!=null || v.stopCount!=0 ||
                v.editor.CurrentIsEnabled==0 || v.draft || v.busy || HasExtras(doc,v)) return false;
        }
        bool hint=PendingHint(doc,v);
        if (v.chat!=op.chat || Chat(doc)!=op.chat)
            throw new Exception("Open the saved project chat in Gemini and retry.");
        // Completed Work threads may expose a response without a query node.
        return WorkSourceReady(op.after,v.last,v.busy,v.draft,hint) &&
            (v.chat==Home(v.chat) || !String.IsNullOrEmpty(v.last)) && EditorUnchanged(v,v.editorText);
    }

    // Stop replaces Send while generating. A rotating hint can still be
    // present then, and a user can also type a real draft during generation.
    // Use the editor structure independently of the state of the reply.
    internal static bool EditorHasDraft(string text,bool canSend,bool task,string classes,
                                        Func<bool> hasExtras,Func<bool> emptyPrompt)
    {
        if (canSend) return true;
        if (!BlankEditor(classes)) return text!="" || hasExtras();
        if (HasDraft(text,false,task,classes,()=>false)) return !emptyPrompt();
        return hasExtras();
    }

    // Gemini can render a rotating suggestion as a separate label before
    // Quill's empty paragraph. Chromium includes both in Value. Neither
    // the wording nor the length of a suggestion identifies a blank editor.
    internal static bool EmptyPromptShape(string value, string classes, bool canSend,
                                          string[] rows, bool separate, bool extras)
    {
        return !canSend && !extras && separate && BlankEditor(classes) &&
            !String.IsNullOrWhiteSpace(value) && rows.Length==2 && rows[0]==value &&
            (rows[1]=="\n" || rows[1]=="\r\n" || rows[1]=="\r");
    }

    static bool HasEmptyPrompt(AutomationElement doc, View view, bool verifiedPictures=false)
    {
        var editor=view.editor;
        if (!BlankEditor(editor.CachedClassName)) return false;
        var rows=Under(editor,Is(ControlType.Text),AutomationElementIdentifiers.NameProperty)
            .Take(3).ToArray();
        if (rows.Length!=2) return false;
        var walker=client.RawViewWalker;
        var label=walker.GetParentElement(rows[0]);
        var paragraph=walker.GetParentElement(rows[1]);
        if (label==null || paragraph==null || label.CurrentAriaRole!="group" ||
            paragraph.CurrentAriaRole!="group") return false;
        var first=walker.GetParentElement(label);
        var second=walker.GetParentElement(paragraph);
        bool separate=first!=null && second!=null && client.CompareElements(label,paragraph)==0 &&
            client.CompareElements(first,editor)!=0 && client.CompareElements(second,editor)!=0;
        return EmptyPromptShape(view.editorText,editor.CachedClassName,!verifiedPictures && view.send!=null,
            rows.Select(e=>e.CachedName).ToArray(),separate,!verifiedPictures && HasExtras(doc,view)) &&
            EditorUnchanged(view,view.editorText);
    }
    // UIA can return the follow-up hint as Value even on the blank Chat page.
    // Without positive evidence of an empty editor, protect the text as a draft.
    internal static bool HasDraft(string text, bool canSend, bool task,
                                  string editorClass=null, Func<bool> hasExtras=null)
    {
        if (canSend) return true;
        if (new[]{"","问问 Gemini","Ask Gemini","問問 Gemini"}.Contains(text)) return false;
        if (FollowUpHints.Contains(text))
            return !task && (!BlankEditor(editorClass) || hasExtras==null || hasExtras());
        return !task || !new[]{"描述任务","描述任務","Describe a task","Describe your task"}.Contains(text);
    }
    static bool IsPlanPill(AutomationElement group)
    {
        if (!(group.CachedClassName??"").Split(' ').Contains("remy-plan-pill")) return false;
        var parent=client.ControlViewWalker.GetParentElement(group);
        return parent!=null && parent.CurrentAriaRole=="main" &&
            (parent.CurrentClassName??"").Split(' ').Contains("chat-app");
    }
    static readonly string[] Tasks = { "任务", "任務", "Task", "Tasks" };
    static readonly string[] Chats = { "对话", "對話", "聊天", "Chat", "Conversation" };
    const string NoChat = "Gemini Chat mode could not be verified. Nothing was sent.";
    const string NoTasks = "Gemini Task mode is unavailable. Nothing was sent.";
    static UI.IUIAutomationTogglePattern ModeToggle(AutomationElement doc, string[] names)
    {
        var choices = Under(doc, Is(ControlType.Button)).Where(e =>
            names.Contains((e.CurrentName ?? "").Trim()) && e.CurrentIsEnabled!=0).Take(2).ToList();
        if (choices.Count!=1) return null;
        return choices[0].GetCurrentPattern(TogglePattern.Pattern.Id) as UI.IUIAutomationTogglePattern;
    }
    static bool TaskSelected(AutomationElement doc)
    {
        var toggle=ModeToggle(doc,Tasks);
        return toggle!=null && toggle.CurrentToggleState==UI.ToggleState.ToggleState_On;
    }
    static bool ChatSelected(AutomationElement doc)
    {
        var chat=ModeToggle(doc,Chats);
        var task=ModeToggle(doc,Tasks);
        return chat!=null && chat.CurrentToggleState==UI.ToggleState.ToggleState_On &&
            task!=null && task.CurrentToggleState==UI.ToggleState.ToggleState_Off;
    }
    static void SelectMode(Input op, IntPtr window)
    {
        AutomationElement doc;
        var view=CheckedView(op,window,out doc);
        if (op.chat!=Home(op.chat) || view.draft || view.query!=null || view.answer!=null)
            throw new Exception("A blank Gemini chat could not be verified. Nothing was sent.");
        var toggle=ModeToggle(doc,op.plain ? Chats : Tasks);
        string unavailable=op.plain ? NoChat : NoTasks;
        if (toggle==null) throw new Exception(unavailable);
        if (toggle.CurrentToggleState==UI.ToggleState.ToggleState_On) return;
        if (toggle.CurrentToggleState!=UI.ToggleState.ToggleState_Off || Chat(doc)!=op.chat)
            throw new Exception(unavailable);
        background.EnsureBackground();
        toggle.Toggle();
        for (int i=0; i<10; i++)
        {
            Thread.Sleep(160);
            if (i==2 || i==6) background.Refresh();
            doc=Document();
            if (Chat(doc)!=op.chat) break;
            if (op.plain ? ChatSelected(doc) : TaskSelected(doc)) return;
        }
        throw new Exception(unavailable);
    }
    static AutomationElement ModelButton(AutomationElement doc)
    {
        var buttons=Under(doc,Is(ControlType.Button),AutomationElementIdentifiers.NameProperty).Where(b =>
            Regex.IsMatch(b.CachedName??"", @"^(打开模式选择器，当前模式为|開啟模式選擇器|Open mode selector|Open model picker)",RegexOptions.IgnoreCase)).Take(2).ToArray();
        return buttons.Length==1 ? buttons[0] : null;
    }
    static UI.IUIAutomationExpandCollapsePattern ModeMenu(AutomationElement doc)
    {
        var button=ModelButton(doc);
        if (button==null || button.CurrentIsEnabled==0) throw new Exception(NoModel);
        return (UI.IUIAutomationExpandCollapsePattern)button.GetCurrentPattern(ExpandCollapsePattern.Pattern.Id);
    }
    const string NoModel = "The selected Gemini model is unavailable. Nothing was sent.";
    static string Model(string label)
    {
        var names = Regex.Matches(label??"", @"(?<![a-zA-Z0-9_-])(Neon|Carbon|Helium)(?![a-zA-Z0-9_-])");
        return names.Count==1 ? names[0].Value : "";
    }
    static string ChatModel(string label)
    {
        // Auto is a real option in the regular chat menu, not a task model.
        if (!Regex.IsMatch(label??"", @"(?<![a-zA-Z0-9_-])(Auto|Automatic|自动|自動)(?![a-zA-Z0-9_-])"))
            return Model(label);
        return Regex.IsMatch(label, @"Neon|Carbon|Helium") ? "" : "Auto";
    }
    static string CurrentModel(AutomationElement doc, bool plain=false)
    {
        var button=ModelButton(doc);
        return button==null ? "" : plain ? ChatModel(button.CurrentName) : Model(button.CurrentName);
    }
    // After a sidebar or quota round-trip the editor and last answer can
    // appear several frames before the picker. Only observe until it exists.
    internal static string AwaitTaskModel(Func<string> sample, Action repaint, Action<int> wait)
    {
        for (int i=0;i<12;i++)
        {
            if (i==1 || i==5 || i==9) repaint();
            if (i>0) wait(175);
            string model=sample();
            if (!String.IsNullOrEmpty(model)) return model;
        }
        throw new Exception(NoModel);
    }
    static bool IsTask(AutomationElement doc)
    {
        string chat=Chat(doc);
        if (chat=="") return false;
        if (chat==Home(chat)) return TaskSelected(doc);
        return Under(doc,Is(ControlType.Group),AutomationElementIdentifiers.ClassNameProperty).Any(IsPlanPill);
    }
    static void VerifyChannel(AutomationElement doc, Input op)
    {
        if (op.plain)
        {
            if (IsTask(doc) || (op.chat==Home(op.chat) && !ChatSelected(doc)))
                throw new Exception(NoChat);
            return;
        }
        if (!IsTask(doc)) throw new Exception(NoTasks);
    }
    static void VerifyMode(AutomationElement doc, Input op)
    {
        VerifyChannel(doc,op);
        if (op.plain && String.IsNullOrEmpty(op.model)) return;
        if (String.IsNullOrEmpty(op.model) || op.model!=(op.plain ? ChatModel(op.model) : Model(op.model))
                || CurrentModel(doc,op.plain)!=op.model)
            throw new Exception(NoModel);
    }
    const string ModelLocked = "Gemini requires an upgrade for this model. Choose another model. Nothing was sent.";
    static bool DismissUpgrade(AutomationElement doc, string model)
    {
        if (model!="Carbon" || Under(doc,Is(ControlType.Edit)).Any()) return false;
        var headings=Under(doc,Is(ControlType.Text)).Where(e=>e.CurrentAriaRole=="heading" &&
            new[]{"解锁Carbon","解鎖Carbon","UnlockCarbon"}.Contains((e.CurrentName??"").Replace(" ",""))).Take(2).ToList();
        if (headings.Count!=1) return false;
        // Dismiss only the selector's own offer. Never confirm or buy anything.
        var buttons=Under(doc,Is(ControlType.Button)).ToList();
        if (!buttons.Any(e=>new[]{"升级","升級","Upgrade"}.Contains(e.CurrentName))) return false;
        var later=buttons.Where(e=>new[]{"以后再说","以後再說","Maybe later","Not now"}.Contains(e.CurrentName)).Take(2).ToList();
        if (later.Count==1 && later[0].CurrentIsEnabled!=0)
        {
            var invoke=later[0].GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
            background.EnsureBackground();
            if (invoke!=null)
            {
                invoke.Invoke();
                Thread.Sleep(300);
                background.Refresh();
            }
        }
        return true;
    }
    static void WaitForChatEditor(Input op, IntPtr hwnd)
    {
        // The Chat toggle can change before Chromium replaces the Task
        // editor. Wait for the empty editor, without ever clearing text.
        for (int i=0; i<12; i++)
        {
            AutomationElement current;
            var editor=CheckedView(op,hwnd,out current);
            if (editor.send!=null) break;
            if (!editor.draft && ChatSelected(current)) return;
            if (i==1 || i==5 || i==9) background.Refresh();
            Thread.Sleep(220);
        }
        throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
    }
    static void PrepareMode(Input op, IntPtr hwnd)
    {
        bool follow=op.plain && String.IsNullOrEmpty(op.model);
        if (!follow && (String.IsNullOrEmpty(op.model) ||
            op.model!=(op.plain ? ChatModel(op.model) : Model(op.model)))) throw new Exception(NoModel);
        if (op.chat==Home(op.chat))
        {
            SelectMode(op,hwnd);
            if (op.plain) WaitForChatEditor(op,hwnd);
        }
        if (follow) return;
        AutomationElement doc;
        var view=CheckedView(op,hwnd,out doc);
        VerifyChannel(doc,op);
        if (view.draft) throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
        string current=CurrentModel(doc,op.plain);
        if (!op.plain && current=="")
        {
            current=AwaitTaskModel(delegate {
                AutomationElement fresh;
                var ready=CheckedView(op,hwnd,out fresh);
                VerifyChannel(fresh,op);
                if (ready.draft) throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
                return CurrentModel(fresh);
            },background.Refresh,Thread.Sleep);
        }
        if (current==op.model) return;
        // A collapsed renderer may need a frame before it exposes the menu.
        // Opening the selector is safe to repeat. Choosing a model is not.
        bool clicked=false;
        for(int attempt=0; attempt<2 && !clicked; attempt++)
        {
            view=CheckedView(op,hwnd,out doc);
            VerifyChannel(doc,op);
            if (view.draft) throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
            var menu=ModeMenu(doc);
            if (menu==null) throw new Exception(NoModel);
            background.EnsureBackground();
            if ((int)menu.CurrentExpandCollapseState==0) menu.Expand();
            try
            {
                for(int i=0;i<8;i++)
                {
                    Thread.Sleep(140);
                    doc=Document();
                    if (Chat(doc)!=op.chat) throw new Exception(NoModel);
                    var choices=Under(doc, client.CreateOrCondition(Is(ControlType.MenuItem),Is(ControlType.RadioButton))).Where(e=>
                        e.CurrentAriaRole=="menuitemradio" &&
                        (op.plain ? ChatModel(e.CurrentName) : Model(e.CurrentName))==op.model).Take(2).ToArray();
                    if (choices.Length==0) { if(i==3) background.Refresh(); continue; }
                    if (choices.Length!=1 || choices[0].CurrentIsEnabled==0 ||
                        (int)ModeMenu(doc).CurrentExpandCollapseState!=1) throw new Exception(NoModel);
                    var choose=choices[0].GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
                    view=CheckedView(op,hwnd,out doc);
                    VerifyChannel(doc,op);
                    if (choose==null || view.draft || Chat(doc)!=op.chat)
                        throw new Exception(NoModel);
                    background.EnsureBackground();
                    clicked=true;
                    choose.Invoke();
                    break;
                }
            }
            finally
            {
                doc=Document();
                if (!clicked && Chat(doc)==op.chat && (int)ModeMenu(doc).CurrentExpandCollapseState==1)
                    ModeMenu(doc).Collapse();
            }
        }
        for(int i=0; clicked && i<10; i++)
        {
            Thread.Sleep(160);
            if (i==2 || i==6) background.Refresh();
            doc=Document();
            if (Chat(doc)!=op.chat) break;
            if (ModelButton(doc)==null && DismissUpgrade(doc,op.model)) throw new Exception(ModelLocked);
            if (CurrentModel(doc,op.plain)==op.model && (int)ModeMenu(doc).CurrentExpandCollapseState==0)
            {
                VerifyMode(doc,op);
                return;
            }
        }
        throw new Exception(NoModel);
    }
    static bool MatchesPrevious(View v,string previousId)
    {
        return String.IsNullOrEmpty(previousId) ? v.previousQuery==null :
            v.previousId==previousId;
    }
    static object ExportImage(Input op, AutomationElement doc, View v)
    {
        const string changed="Gemini image is no longer available.";
        // A new draft is independent of the last submitted question. Only
        // access the matching answer's image menu. Never touch the editor.
        if (v.taskMode || v.busy || !op.plain || Temporary(doc) || !MatchesPrevious(v,op.previousId) ||
            String.IsNullOrEmpty(op.after) || op.after!=v.last || v.queryId!=op.queryId ||
            String.IsNullOrEmpty(op.body) || TextOf(v.query,true)!=op.body ||
            op.imageIndex<0 || op.imageIndex>=v.images.Count || client.AutoSetFocus!=0)
            throw new Exception(changed+" Reply no longer matches.");
        var hwnd=Windows().Single();
        var card=v.images[op.imageIndex];
        // A restored renderer can expose the card before laying out its controls.
        // Only explicit pre-invocation failures may be retried by the caller.
        var pending=new { downloaded=false, retryable=true };
        var images=Under(card,Is(ControlType.Image)).Take(2).ToArray();
        var buttons=Under(card,Is(ControlType.Button)).Where(e=>
            new[]{"更多选项","更多選項","More options","More actions"}.Contains(e.CurrentName)).Take(2).ToArray();
        if (images.Length>1 || buttons.Length>1) throw new Exception(changed+" Ambiguous image controls.");
        if (images.Length==0 || buttons.Length==0) return pending;
        var box=images[0].CurrentBoundingRectangle;
        if (box.right-box.left<48 || box.bottom-box.top<48 || buttons[0].CurrentIsEnabled==0) return pending;
        var toggle=buttons[0].GetCurrentPattern(ExpandCollapsePattern.Pattern.Id) as UI.IUIAutomationExpandCollapsePattern;
        if (toggle==null || Chat(doc)!=v.chat || Windows().Single()!=hwnd) throw new Exception(changed+" Missing image menu toggle.");
        bool invoked=false;
        bool opened=(int)toggle.CurrentExpandCollapseState==0;
        if (opened && Under(doc,Is(ControlType.Menu)).Any()) throw new Exception(changed+" Another menu is open.");
        if (opened) toggle.Expand();
        try
        {
            for (int attempt=0;attempt<24;attempt++)
            {
                Thread.Sleep(120);
                var current=Document();
                if (Chat(current)!=v.chat || Windows().Single()!=hwnd) throw new Exception(changed+" Window changed.");
                var menus=Under(current,Is(ControlType.Menu)).Where(e=>
                    (e.CurrentClassName??"").Split(' ').Contains("generated-image-overflow-menu")).ToArray();
                if (menus.Length==0 || (int)toggle.CurrentExpandCollapseState!=1) continue;
                if (menus.Length!=1) throw new Exception(changed+" Multiple image menus.");
                var options=Under(menus[0],Is(ControlType.MenuItem)).Where(e=>
                    new[]{"下载","下載","Download","下载原图","下载图片","Download full size","Download image"}.Contains(e.CurrentName)).ToArray();
                if (options.Length==0) continue;
                var check=new View(current);
                if (options.Length!=1 || check.busy || check.draft!=v.draft || check.editorText!=v.editorText ||
                    check.taskMode || check.queryId!=v.queryId || !MatchesPrevious(check,op.previousId) ||
                    check.last!=v.last || check.images.Count!=v.images.Count || Temporary(current))
                    throw new Exception(changed+" Reply changed while opening menu.");
                if (client.CompareElements(card,check.images[op.imageIndex])==0) throw new Exception(changed+" Image changed.");
                if ((int)toggle.CurrentExpandCollapseState!=1 || options[0].CurrentIsEnabled==0) continue;
                var action=options[0].GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
                if (action==null || Chat(current)!=v.chat) throw new Exception(changed+" No download action.");
                long invokedMs=(DateTime.UtcNow.Ticks-621355968000000000L)/TimeSpan.TicksPerMillisecond;
                action.Invoke();
                invoked=true;
                return new {downloaded=true,invokedMs,width=box.right-box.left,height=box.bottom-box.top};
            }
            return pending;
        }
        finally
        {
            if (opened && !invoked && Chat(doc)==v.chat && (int)toggle.CurrentExpandCollapseState==1) toggle.Collapse();
        }
    }
    static object Run(Input op)
    {
        if (op.op == "client_status")
        {
            // A hidden tray window or a page without an editor is not an exit.
            var clients = Process.GetProcessesByName("Gemini");
            foreach (var process in clients) process.Dispose();
            return new { running = clients.Length != 0 };
        }
        if (op.op == "setup_status") return SetupStatus();
        if (op.op == "open") return OpenDesktop();
        if (op.op == "warm_start") return WarmStart();
        if (op.op == "usage" || op.op == "sync_usage") return ReadUsage(op.op=="sync_usage");
        if (op.op == "resume_usage") return ResumeUsageChat(op.target,op.work);
        var doc = Document(op.op=="inspect" || op.op=="read");
        if (op.op != "inspect" && (String.IsNullOrEmpty(op.chat) || Chat(doc) != op.chat))
            throw new Exception("请在 Gemini 切回本项目绑定的对话。");
        var v = new View(doc,op.op=="read" || (op.op=="inspect" && op.plain));
        if (op.op == "inspect")
        {
            var link = NavigationLink(doc,v.chat);
            var handles = Windows();
            bool temporary=Temporary(doc);
            return new { v.title, v.chat, v.last, v.busy, v.draft, v.taskMode, model=CurrentModel(doc,!v.taskMode), blank = v.query == null && v.answer == null,
                hasQuery = v.query != null, hasAnswer = v.answer != null, hasSend = v.send != null,
                pendingHint = PendingHint(doc,v), hasAttachments = v.draft && HasExtras(doc,v),
                hasStop = v.stopCount == 1,
                plainDraft=!temporary && CanPreserve(doc,v),
                temporary, activity=v.busy && !temporary && !v.taskMode ? v.activity : "",
                chatSelected = v.chat==Home(v.chat) && ChatSelected(doc),
                canCreate = link != null && (bool)link.GetCurrentPropertyValue(AutomationElementIdentifiers.IsInvokePatternAvailableProperty.Id),
                minimized = handles.Count == 1 && IsIconic(handles[0]),
                foreground = handles.Count == 1 && GetForegroundWindow() == handles[0],
                consoleInFront = IsConsole(GetForegroundWindow()),cloaked=Cloaked(handles.Single()),
                editorOffscreen = v.editor.CurrentIsOffscreen!=0, editorEnabled = v.editor.CurrentIsEnabled!=0,
                editorFocused = v.editor.CurrentHasKeyboardFocus!=0, autoFocus=client.AutoSetFocus!=0,
                editorLength = ValueOf(v.editor).Length };
        }
        if (v.chat != op.chat) throw new Exception("会话已改变，操作已停止。");
        if (op.op=="check_task_draft") return new { matches=MatchesTaskDraft(op,doc,v) };
        if (op.op=="release_task_draft") return new { released=ReleaseTaskDraft(op) };
        if (op.op=="restore_draft") return RestoreDraft(op,doc,v);
        if (op.op=="export_image") return ExportImage(op,doc,v);
        if (op.op == "stop_chat")
        {
            // The send helper still owns the window guard. No focus changes,
            // keystrokes, navigation, retries or ambiguous stop targets.
            if (!op.plain || String.IsNullOrEmpty(op.body) || String.IsNullOrEmpty(op.queryId) ||
                op.chat==Home(op.chat) || v.taskMode || v.draft || !v.busy || v.stopCount!=1 ||
                v.queryId!=op.queryId || Temporary(doc) || v.stop.CurrentIsEnabled==0 ||
                !MatchesPrevious(v,op.after) || (!String.IsNullOrEmpty(op.after) && v.last==op.after) ||
                Regex.Replace(TextOf(v.query,true).Trim(),@"\s+"," ")!=Regex.Replace(op.body.Trim(),@"\s+"," "))
                return new { requested=false };
            var invoke=v.stop.GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
            if (invoke==null || client.AutoSetFocus!=0 || Windows().Count!=1 ||
                Chat(doc)!=op.chat || v.query.CurrentAutomationId!=op.queryId ||
                !Stops.Contains(v.stop.CurrentName)) return new { requested=false };
            invoke.Invoke();
            return new { requested=true };
        }
        if (op.op == "prepare_chat")
        {
            if (!op.plain || !String.IsNullOrEmpty(op.body) || !String.IsNullOrEmpty(op.model) ||
                op.chat!=Home(op.chat) || v.draft || v.busy || Temporary(doc)) throw new Exception(NoChat);
            var hwnd=Windows().Single();
            background=BackgroundWindow.Prepare(hwnd,true);
            PrepareMode(op,hwnd);
            VerifyMode(Document(),op);
            return new { ready=true };
        }
        if (op.op == "refresh_saved")
        {
            // A covered Work window can freeze on a bare URL after a quota
            // visit. Only refresh an inactive window at the exact saved URL.
            var hwnd = Windows().Single();
            bool partial=op.plain && !v.taskMode && !String.IsNullOrEmpty(op.after) && v.last==op.after;
            if ((!op.work && !IsIconic(hwnd)) || GetForegroundWindow()==hwnd || Cloaked(hwnd) ||
                v.busy || v.draft || (v.answer!=null && !partial) || v.query!=null ||
                Temporary(doc) || Chat(doc)!=op.chat || op.chat==Home(op.chat) || Windows().Single()!=hwnd)
                return new { restored=false };
            background=BackgroundWindow.Prepare(hwnd,op.work);
            return new { restored=background.Active, background=background.Active };
        }
        if (op.op == "wake_echo")
        {
            // After Invoke a covered renderer can keep showing the old
            // question, answer and even the original draft. Repaint only
            // that exact frame. This operation cannot edit or submit.
            var hwnd=Windows().Single();
            if (op.plain || op.preserveDraft || op.pictures!=null || !v.taskMode ||
                v.busy || v.stopCount!=0 || v.query==null || v.answer==null || Temporary(doc) ||
                v.chat==Home(v.chat) || String.IsNullOrEmpty(op.after) || v.last!=op.after ||
                String.IsNullOrEmpty(op.queryId) || v.queryId!=op.queryId ||
                !Regex.IsMatch(op.body??"", @"^\[GCX/[0-9a-f]{16}\] 你是本地项目的规划和验收者。") ||
                (v.draft ? !MatchesTaskDraft(op,doc,v) : HasExtras(doc,v)) ||
                v.query.CurrentAutomationId!=op.queryId || v.answer.CurrentAutomationId!=op.after ||
                !EditorUnchanged(v,v.editorText) || Chat(doc)!=op.chat || Windows().Single()!=hwnd ||
                GetForegroundWindow()==hwnd || Cloaked(hwnd))
                return new { restored=false };
            background=BackgroundWindow.Prepare(hwnd,true);
            return new { restored=background.Active, background=background.Active };
        }
        if (op.op == "wake_reply")
        {
            var hwnd = Windows().Single();
            if (op.plain)
            {
                // This operation only repaints an already minimized window.
                // A draft may have appeared after submission. Match the
                // submitted turn itself and leave the editor unchanged.
                if (!IsIconic(hwnd) || v.taskMode || Temporary(doc) ||
                    v.query==null || v.queryId!=op.queryId || String.IsNullOrEmpty(op.body) ||
                    TextOf(v.query,true)!=op.body || Chat(doc)!=op.chat ||
                    !MatchesPrevious(v,op.after))
                    return new { restored=false };
                background=BackgroundWindow.Prepare(hwnd);
                return new { restored=background.Active, background=background.Active };
            }
            if (!IsIconic(hwnd) || !v.taskMode || Temporary(doc) || v.draft || v.query==null ||
                !MatchesTaskFrame(op.body,TextOf(v.query,true),v.busy,op.after,v.last,op.queryId,v.queryId) ||
                v.query.CurrentAutomationId!=v.queryId || Chat(doc)!=op.chat)
                return new { restored=false };
            background=BackgroundWindow.Prepare(hwnd);
            return new { restored=background.Active, background=background.Active };
        }
        if (op.op == "new_chat" || op.op == "restore_chat")
        {
            bool restore = op.op == "restore_chat";
            bool work = restore && op.work && !op.plain && !op.preserveDraft;
            if (work)
            {
                if (!CheckWorkSource(op,doc,v))
                {
                    var sourceWindow=Windows().Single();
                    if (!v.draft && !v.busy && v.last=="" && v.query==null &&
                        GetForegroundWindow()!=sourceWindow && !Cloaked(sourceWindow))
                        background=BackgroundWindow.Prepare(sourceWindow,true);
                    return new { opened=false, loading=true, sourcePending=true,
                        background=background!=null && background.Active };
                }
            }
            else
            {
                if (v.last != op.after || v.busy || v.draft!=op.preserveDraft ||
                    (op.preserveDraft && (!op.plain || !CanPreserve(doc,v))))
                    throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
                if (Temporary(doc)) throw new Exception("请关闭临时聊天模式并新建任务。");
            }
            var hwnd=Windows().Single();
            // A covered normal window can also defer the sidebar navigation.
            // Keep it painting until the verified destination is readable.
            background=BackgroundWindow.Prepare(hwnd,true);
            if (background.Active) doc=Document();
            var link = NavigationLink(doc,op.chat,restore ? op.target ?? "" : null);
            var invoke = link == null ? null : link.GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
            if (invoke == null)
            {
                // No invoke was attempted. Keep a minimized renderer awake
                // until the controller has sampled the page again.
                return new { opened=false, loading=true, background=background.Active };
            }
            // Let Gemini keep its own draft when navigating. The encrypted
            // fallback covers clients which discard it on a thread change.
            // No draft text is returned to GCX or typed into the destination.
            if (op.preserveDraft)
                ParkDraft(op,hwnd,v.editorText,true);
            var current = new View(doc);
            if (work)
            {
                if (!CheckWorkSource(op,doc,current) || Chat(link)!=op.target)
                    return new { opened=false, loading=true, sourcePending=true, background=background.Active };
            }
            else if (current.chat != op.chat || current.last != op.after || current.busy ||
                current.draft!=op.preserveDraft || (op.preserveDraft && (current.editorText!=v.editorText ||
                    !CanPreserve(doc,current) || EditorText(current.editor)!=v.editorText)) ||
                Temporary(doc) || Chat(doc) != op.chat || Chat(link) != (restore ? op.target : Home(op.chat)))
                throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
            if (Windows().Single()!=hwnd || client.AutoSetFocus!=0 || (op.idleHome && GetForegroundWindow()==hwnd))
                throw new Exception("The Gemini control changed. Check the chat before trying again.");
            background.EnsureBackground();
            invoke.Invoke();
            return new { opened=true, background=background.Active };
        }
        if (op.op == "read")
        {
            string question = TextOf(v.query, true), response = v.taskMode ? TextOf(v.answer,false) : ChatText(v.answer);
            // Reconnect and recovery use this observation to verify the
            // same constraints as wake_reply, including for Task threads.
            bool temporary=Temporary(doc);
            // A desktop status/pause command may be entered before the previous
            // answer is consumed. Only retain the immediately preceding GCX round.
            string previous = "", reply = "";
            if (Regex.IsMatch(question, @"^/?gcx[\s:：]", RegexOptions.IgnoreCase))
            {
                var q = TextOf(v.previousQuery, true);
                if (q.StartsWith("[GCX/")) { previous = q; reply = TextOf(v.previousAnswer, false); }
            }
            if (Chat(doc) != op.chat) throw new Exception("已切换会话，未接收消息。");
            return new { v.chat, v.last, v.busy, v.draft, v.taskMode, question, response, previous, reply, v.queryId,
                hasAttachments=v.draft && HasExtras(doc,v),
                plainDraft=!temporary && CanPreserve(doc,v), draftSaved=!v.taskMode && File.Exists(DraftPath(v.chat)),
                imageCount=temporary || v.taskMode ? 0 : v.images.Count,
                hasStop=v.stopCount==1 && v.stop.CurrentIsEnabled!=0,
                activity=v.busy && !temporary ? v.activity : "",
                v.previousId,
                hasPrevious = v.previousQuery != null, temporary,
                minimized = (!v.taskMode || v.busy || question.StartsWith("[GCX/",StringComparison.Ordinal))
                            && IsIconic(Windows().Single()) };
        }
        if (op.op != "send" || String.IsNullOrEmpty(op.body) || op.body.Length > 12500)
            throw new Exception("无效的发送请求。");
        if (Temporary(doc)) throw new Exception("请关闭临时聊天模式并新建任务。");
        if (String.IsNullOrEmpty(op.after) && (v.chat != Home(v.chat) || v.query != null || v.answer != null))
            throw new Exception("A blank Gemini chat could not be verified. Nothing was sent.");
        var window=Windows().Single();
        if (op.reuseReport)
        {
            // Never fill, clear, select a model, or upload on this path. A
            // background Chromium editor can retain its internal focus flag.
            // Yield to the user if the actual Gemini window comes forward.
            if (op.pictures!=null || GetForegroundWindow()==window || !MatchesTaskDraft(op,doc,v))
                throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
            background=BackgroundWindow.Prepare(window);
            var submit=ReadySend(op,window);
            if (submit==null) throw new Exception("Gemini editor is unavailable. Nothing was sent.");
            submit();
            return new { sent=true, verify=true, background=background.Active, echoQuery=v.queryId };
        }
        if (v.last != op.after || v.busy || v.draft!=op.preserveDraft ||
            (op.preserveDraft && (!op.plain || !CanPreserve(doc,v))))
            throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
        // An ordinary task editor often updates in place. Moving a responsive
        // window can invalidate the placement between SetValue and Invoke.
        // Still prepare minimized windows, new chats and model changes up front.
        bool warm=op.plain || String.IsNullOrEmpty(op.after) || CurrentModel(doc,false)!=op.model;
        if (op.pictures!=null) PrepareUploadWindow(window);
        background=BackgroundWindow.Prepare(window,warm && op.pictures==null);
        string original=null;
        if (op.preserveDraft)
        {
            // Clearing the editor creates an extra resize/minimize cycle on
            // Gemini Desktop. Replace once when no model change is needed.
            bool replace=String.IsNullOrEmpty(op.model) || CurrentModel(doc,true)==op.model;
            // ParkDraft can clear the old text before Submit writes the new
            // prompt. Do not treat such a failure as safe for a fresh write.
            draftEditAttempted=!replace;
            ParkDraft(op,window,v.editorText,replace);
            if (replace) original=v.editorText;
        }
        if (original==null) PrepareMode(op,window);
        if (op.pictures!=null) UploadAndSubmit(op,window);
        else Submit(op,window,original);
        return new { sent=true, verify=true, background=background.Active,
            echoQuery=op.plain || op.pictures!=null ? "" : v.queryId };
    }
    // Chromium can replace the editor, document or Send button on a render.
    // Retry discovery against a fresh tree, never the final button action.
    static bool Stale(Exception e)
    {
        return e is ElementNotAvailableException || e is ElementNotEnabledException ||
               e.HResult == unchecked((int)0x80040201) || e.HResult == unchecked((int)0x80040200);
    }

    internal static object FailureDetails(Exception e,bool beforeSend,bool wrotePrompt,bool editedDraft)
    {
        // Only a failure before the first possible SetValue is eligible for
        // a preparation retry. Undoing a draft does not reset that boundary.
        return new { error=e.Message,beforeSend,beforeWrite=beforeSend && !wrotePrompt && !editedDraft,
            stale=Stale(e) };
    }

    internal static void Deliver(Func<Action> editor, Func<Action> prepare, Action refresh, Action<int> wait)
    {
        Action write = null;
        for (int i = 0; i < 3 && write == null; i++)
        {
            if (i > 0) wait(220);
            try { write = editor(); }
            catch (Exception ex) { if (!Stale(ex)) throw; }
        }
        if (write == null) throw new Exception("Gemini editor is unavailable. Nothing was sent.");
        // A stale exception can follow a successful SetValue. From here
        // on only check for the exact draft. Never write a second time.
        try { write(); }
        catch (Exception ex) { if (!Stale(ex)) throw; }
        Action invoke = null;
        for (int i = 0; i < 10 && invoke == null; i++)
        {
            wait(150);
            try
            {
                invoke = prepare();
                // A slow accessibility frame may already contain the complete
                // draft. Probe it before disturbing the window placement.
                if (invoke==null && (i==2 || i==6)) refresh();
            }
            catch (Exception ex) { if (!Stale(ex)) throw; }
        }
        if (invoke == null)
            throw new Exception("Gemini did not confirm the draft. Check its input box before trying again.");
        // This is the only call which can submit. An exception here can also
        // mean the button disappeared because Gemini accepted the message.
        invoke();
    }

    static View CheckedView(Input op, IntPtr window, out AutomationElement doc, bool settling=false)
    {
        background.EnsureBackground();
        var windows=Windows();
        if (settling && windows.Count==0) { doc=null; return null; }
        if (windows.Single() != window || client.AutoSetFocus != 0)
            throw new Exception("The Gemini control changed. Check the chat before trying again.");
        View view;
        try
        {
            doc = Document();
            view = new View(doc);
        }
        catch (MissingView)
        {
            if (!settling) throw;
            doc=null;
            return null;
        }
        if (settling && view.chat==op.chat && view.last=="" && !String.IsNullOrEmpty(op.after) &&
            view.stopCount==0) return null;
        if (view.chat != op.chat || view.last != op.after || view.busy || Temporary(doc) ||
            (String.IsNullOrEmpty(op.after) && (view.query != null || view.answer != null)))
            throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
        return view;
    }

    static Action ReadySend(Input op, IntPtr window)
    {
        AutomationElement doc;
        var ready = CheckedView(op,window,out doc,settling:op.pictures!=null);
        if (ready==null) return null;
        VerifyMode(doc,op);
        if (op.reuseReport && !MatchesTaskDraft(op,doc,ready))
            throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
        if (ready.send == null || EditorText(ready.editor) != op.body) return null;
        var send = ready.send.GetCurrentPattern(InvokePattern.Pattern.Id) as UI.IUIAutomationInvokePattern;
        if (send == null) return null;
        // Replacing the draft can also replace the attachment nodes. Wait
        // for all of them again, without filling the editor a second time.
        if (op.pictures!=null && !MatchesPictures(doc,ready,op)) return null;
        if ((op.pictures==null && HasExtras(doc,ready)) || ready.send.CurrentIsEnabled==0 ||
            Chat(doc) != op.chat || EditorText(ready.editor) != op.body)
            throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
        return new Action(delegate {
            background.EnsureBackground();
            if (op.reuseReport && (GetForegroundWindow()==window || Windows().Single()!=window ||
                ready.answer.CurrentAutomationId!=op.after || ready.send.CurrentIsEnabled==0 ||
                Chat(doc)!=op.chat || HasExtras(doc,ready) || ValueOf(ready.editor)!=op.body))
                throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
            sendAttempted=true;
            try { send.Invoke(); }
            catch (Exception ex)
            {
                // The control can disappear as the first chat gets its URL.
                // Observe the exact user echo and reply. Never click twice.
                if (!Stale(ex) || (!op.plain && (String.IsNullOrEmpty(op.after) ||
                    !op.body.StartsWith("[GCX/",StringComparison.Ordinal)))) throw;
            }
        });
    }

    static void Submit(Input op, IntPtr window,string original)
    {
        // Do not hold a COM pattern across tree refreshes. Use the same UIA
        // provider that supplied the element, without a second native client.
        Deliver(delegate {
            AutomationElement doc;
            var view = CheckedView(op,window,out doc,settling:op.pictures!=null);
            if (view==null) return null;
            VerifyMode(doc,op);
            string text = view.editorText;
            if (op.pictures!=null && !MatchesPictures(doc,view,op)) return null;
            if (op.pictures!=null ? !BlankWithPictures(doc,view) :
                original==null ? view.draft : (text!=original || !CanPreserve(doc,view)))
            {
                throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
            }
            var value = view.editor.GetCurrentPattern(ValuePattern.Pattern.Id) as UI.IUIAutomationValuePattern;
            if (view.editor.CurrentIsEnabled==0 || value==null || value.CurrentIsReadOnly!=0) return null;
            if (Chat(doc) != op.chat || EditorText(view.editor) != text)
                throw new Exception("The Gemini chat changed or has a draft. Nothing was sent.");
            return new Action(delegate {
                background.EnsureBackground();
                if (Chat(doc)!=op.chat || !EditorUnchanged(view,text)) throw new Exception(DraftChanged);
                promptWritten=true;
                value.SetValue(op.body);
            });
        }, ()=>ReadySend(op,window), delegate {
            // A covered renderer can stop updating even while not minimized.
            // Only request a frame if the exact draft has not appeared yet.
            if (GetForegroundWindow()==window) return;
            if (Windows().Single()!=window || Chat(Document())!=op.chat)
                throw new Exception("The Gemini control changed. Check the chat before trying again.");
            if (!background.Active)
            {
                background.Dispose();
                background=BackgroundWindow.Prepare(window,true);
                // Staging already repaints the covered renderer. Avoid an
                // immediate second minimize/restore between fill and send.
                return;
            }
            background.Refresh();
        }, Thread.Sleep);
    }
    // A short-lived, read-only session. Reuse the COM client, never a UI
    // element or a response. The pipe cannot select a different conversation
    // or execute a write, even if it receives an unexpected command.
    static void Observe()
    {
        string chat=Console.ReadLine();
        if (String.IsNullOrEmpty(chat) || !ChatUrl.IsMatch(chat) || chat==Home(chat))
            throw new Exception("请切回项目绑定的 Gemini 会话。");
        var requests=new BlockingCollection<string>(1);
        var reader=new Thread(delegate()
        {
            try
            {
                string line;
                while ((line=Console.ReadLine())=="read") requests.Add(line);
            }
            catch (IOException) { }
            finally { requests.CompleteAdding(); }
        });
        reader.IsBackground=true;
        reader.Start();
        var request=new Input {op="read",chat=chat};
        string next;
        for (int i=0; i<100 && requests.TryTake(out next,8000); i++)
        {
            Console.WriteLine(Json.Serialize(Run(request)));
            Console.Out.Flush();
        }
    }
    [MTAThread]
    static int Main(string[] args)
    {
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);
        Input input=null;
        try
        {
            BackgroundWindow.SetProcessDpiAwarenessContext(new IntPtr(-4));
            client=BackgroundClient();
            if (args.Length==1 && args[0]=="--observe") { Observe(); return 0; }
            bool turn=args.Length==1 && args[0]=="--turn";
            input = Json.Deserialize<Input>(turn ? Console.ReadLine() : Console.In.ReadToEnd());
            Console.WriteLine(Json.Serialize(Run(input)));
            Console.Out.Flush();
            if (turn && background!=null) background.Hold();
            return 0;
        }
        catch (Exception e)
        {
            bool beforeSend=input!=null && input.op=="send" && !sendAttempted;
            if (beforeSend && input.preserveDraft && promptWritten)
            {
                try { UndoUnsentPrompt(input); } catch { /* keep protected backup */ }
            }
            else if (beforeSend && !input.plain && promptWritten)
            {
                // A lost background placement must not block recovery of
                // our own unsubmitted task. Reconnect can retry the check.
                try
                {
                    if (background!=null) background.Dispose();
                    ReleaseTaskDraft(input);
                }
                catch { /* preserve the original error and never resubmit */ }
            }
            Console.WriteLine(Json.Serialize(FailureDetails(e,beforeSend,promptWritten,draftEditAttempted)));
            return 1;
        }
        finally { if (background!=null) background.Dispose(); RestoreAfterUpload(); }
    }
}
