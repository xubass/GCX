// Exercise the actual compiled delivery policy without a desktop or network.
using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

static class DeliveryChecks
{
    delegate void Deliver(Func<Action> editor, Func<Action> prepare, Action refresh, Action<int> wait);
    static COMException Missing()
    {
        return new COMException("stale",unchecked((int)0x80040201));
    }
    // Exercise the real worker pipe and compiled delivery policy with a
    // local editor that only exposes the draft on the second refresh.
    static void SimulateTurn(Deliver deliver, string folder)
    {
        Console.InputEncoding=new UTF8Encoding(false);
        Console.OutputEncoding=new UTF8Encoding(false);
        string request=Console.ReadLine(), draft=null, visible=null;
        int fills=0, frames=0, clicks=0;
        deliver(()=>new Action(delegate { fills++; draft=request; }),
            ()=>visible==request ? new Action(delegate {
                clicks++;
                File.AppendAllText(Path.Combine(folder,"sent.jsonl"),visible+"\n");
            }) : null,
            delegate { if (++frames==2) visible=draft; },delegate {});
        if (fills!=1 || clicks!=1 || frames!=2) throw new Exception("Delivery counters mismatch");
        Console.WriteLine("{\"sent\":true,\"verify\":true,\"background\":true}");
        Console.Out.Flush();
        string line;
        int updates=0;
        while((line=Console.ReadLine())!=null)
        {
            if(line!="refresh") throw new Exception("Unexpected action after send.");
            updates++;
        }
        File.AppendAllText(Path.Combine(folder,"released.txt"),updates+"\n");
    }
    static int Main(string[] args)
    {
        // Keep a failed native assertion in the test runner, not a Windows
        // crash dialog that can block unattended regression tests.
        try { Check(args); return 0; }
        catch (Exception e) { Console.Error.WriteLine(e); return 1; }
    }
    static void Check(string[] args)
    {
        string folder=AppDomain.CurrentDomain.BaseDirectory;
        bool pipe=args[0]=="--turn";
        var method=Assembly.LoadFrom(pipe ? Path.Combine(folder,"adapter.exe") : args[0]).GetType("GeminiWindow")
            .GetMethod("Deliver", BindingFlags.Static|BindingFlags.NonPublic);
        var deliver=(Deliver)Delegate.CreateDelegate(typeof(Deliver),method);
        if (pipe) { SimulateTurn(deliver,folder); return; }
        var flags=BindingFlags.Static|BindingFlags.NonPublic;
        var verify=method.DeclaringType.GetMethod("VerifyPictures",flags);
        string[] files={"g0123456789ab1.jpg","gfedcba9876542.jpg"};
        var labels=new[]{files[0],files[1]};
        if (!(bool)verify.Invoke(null,new object[]{files,labels,2,false}) ||
            (bool)verify.Invoke(null,new object[]{files,labels,3,false}) ||
            (bool)verify.Invoke(null,new object[]{files,new[]{labels[0]},2,false}) ||
            (bool)verify.Invoke(null,new object[]{files,new[]{labels[1],labels[0]},2,false}) ||
            (bool)verify.Invoke(null,new object[]{files,new[]{labels[0],"other.jpg"},2,false}) ||
            (bool)verify.Invoke(null,new object[]{files,new[]{labels[0],null},2,false}) ||
            (bool)verify.Invoke(null,new object[]{files,labels,2,true}))
            throw new Exception("Every uploaded image must be unambiguously confirmed.");
        var awaitPictures=(Func<Func<bool>,Action<int>,bool>)Delegate.CreateDelegate(
            typeof(Func<Func<bool>,Action<int>,bool>),method.DeclaringType.GetMethod("AwaitPictures",flags));
        string[] three={"g0123456789ab1.jpg","g0123456789ab2.jpg","g0123456789ab3.jpg"};
        int reads=0;
        if (!awaitPictures(delegate {
            switch(++reads) {
                case 1: return false; // modal has not released its owner
                case 2: throw new COMException("renderer not responding yet");
                case 3: return (bool)verify.Invoke(null,new object[]{three,new[]{three[0]},1,false});
                case 4: return true;
                case 5: throw Missing(); // the first complete preview was replaced
                case 6: return (bool)verify.Invoke(null,new object[]{three,three,3,true});
                default: return (bool)verify.Invoke(null,new object[]{three,three,3,false});
            }
        },delegate {}) || reads!=8)
            throw new Exception("A file picker close requires two matching, stable observations.");
        reads=0;
        if (awaitPictures(()=>++reads%2==0,delegate {}) || reads!=80)
            throw new Exception("An unstable attachment set cannot authorize a write.");
        reads=0;
        try {
            awaitPictures(delegate { reads++; throw new InvalidOperationException("changed chat"); },delegate {});
            throw new Exception("Lost the hard stop for a changed chat.");
        } catch(InvalidOperationException) {}
        if (reads!=1) throw new Exception("The wrong chat must not be retried.");
        var ready=(Func<string,string,bool,bool,bool,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,bool,bool,bool,bool>), method.DeclaringType.GetMethod("WorkSourceReady",flags));
        if (!ready("last","last",false,false,false) || ready("last","",false,false,false) ||
            ready("last","other",false,false,false) || ready("last","last",true,false,false) ||
            ready("last","last",false,true,true))
            throw new Exception("Work navigation requires an unchanged frame and an empty editor.");
        bool blocked=false;
        try { ready("last","last",false,true,false); }
        catch (Exception e) { blocked=e.Message.Contains("unsent draft"); }
        if (!blocked) throw new Exception("Work navigation must protect drafts.");
        var failure=(Func<Exception,bool,bool,bool,object>)Delegate.CreateDelegate(
            typeof(Func<Exception,bool,bool,bool,object>), method.DeclaringType.GetMethod("FailureDetails",flags));
        foreach(bool beforeSend in new[]{false,true})
        foreach(bool wrote in new[]{false,true})
        foreach(bool editedDraft in new[]{false,true})
        foreach(Exception error in new Exception[]{Missing(),new InvalidOperationException("not transient")})
        {
            var details=failure(error,beforeSend,wrote,editedDraft);
            var type=details.GetType();
            if ((bool)type.GetProperty("beforeSend").GetValue(details,null)!=beforeSend ||
                (bool)type.GetProperty("beforeWrite").GetValue(details,null)!=(beforeSend && !wrote && !editedDraft) ||
                (bool)type.GetProperty("stale").GetValue(details,null)!=(error is COMException))
                throw new Exception("A failed editor operation was classified incorrectly.");
        }
        var draft=(Func<string,bool,bool,string,Func<bool>,bool>)Delegate.CreateDelegate(
            typeof(Func<string,bool,bool,string,Func<bool>,bool>),
            method.DeclaringType.GetMethod("HasDraft",flags));
        const string emptyEditor="ql-editor textarea new-input-ui ql-blank";
        const string filledEditor="ql-editor textarea new-input-ui";
        var hint=(Func<string,string,bool,string[],bool,bool,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,bool,string[],bool,bool,bool>),method.DeclaringType.GetMethod("EmptyPromptShape",flags));
        string suggestion="Try a different prompt";
        string[] separateRows={suggestion,"\n"};
        if (!hint(suggestion,emptyEditor,false,separateRows,true,false) ||
            hint(suggestion,filledEditor,false,separateRows,true,false) ||
            hint(suggestion,emptyEditor,true,separateRows,true,false) ||
            hint(suggestion,emptyEditor,false,separateRows,true,true) ||
            hint(suggestion,emptyEditor,false,separateRows,false,false) ||
            hint("other",emptyEditor,false,separateRows,true,false) ||
            hint(suggestion,emptyEditor,false,new[]{suggestion},true,false) ||
            hint(suggestion,emptyEditor,false,new[]{suggestion,"draft"},true,false) ||
            hint(suggestion,emptyEditor,false,new[]{suggestion,"\n","extra"},true,false))
            throw new Exception("Only an isolated suggestion above a verified empty paragraph is a hint.");
        var sameAccount=(Func<string,string,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,bool>),method.DeclaringType.GetMethod("SameUsageAccount",flags));
        const string site="https://gemini.google.com/";
        if (!sameAccount(site+"settings/usage",site+"app/abc") ||
            !sameAccount(site+"u/2/usage-limits?pli=1",site+"u/2/app/abc") ||
            sameAccount(site+"usage",site+"u/1/app/abc") ||
            sameAccount(site+"u/1/settings/usage",site+"u/2/app/abc") ||
            sameAccount(site+"u/1/usage",site+"app/abc") ||
            sameAccount(site+"settings/general",site+"app/abc") ||
            sameAccount(site+"usage",site+"app") || sameAccount(site+"usage",site+"app/abc?temporary=1") ||
            sameAccount(site+"usage","https://example.com/app/abc"))
            throw new Exception("Limits recovery must stay in one account and require an exact saved chat.");
        var sameTurn=(Func<bool,string,string,bool,string,string,bool>)Delegate.CreateDelegate(
            typeof(Func<bool,string,string,bool,string,string,bool>),method.DeclaringType.GetMethod("SameUsageTurn",flags));
        var usageOrigin=(Func<string,string,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,bool>),method.DeclaringType.GetMethod("UsageOriginMatches",flags));
        if (!usageOrigin(site+"settings/usage",site+"app") ||
            !usageOrigin(site+"u/2/usage-limits?pli=1",site+"u/2/app/abc") ||
            usageOrigin(site+"u/1/settings/usage",site+"u/2/app/abc") ||
            usageOrigin(site+"usage",site+"u/1/app") ||
            usageOrigin(site+"settings/general",site+"app") ||
            usageOrigin(site+"settings/usage","https://example.com/app"))
            throw new Exception("Quota data and the return link must belong to the original Gemini account.");
        var usageMenu=(Func<bool,int,string,bool>)Delegate.CreateDelegate(
            typeof(Func<bool,int,string,bool>),method.DeclaringType.GetMethod("UsageMenuMatches",flags));
        const string settingsPanel="mat-mdc-menu-panel desktop-settings-menu expanded ia-redesign";
        if (!usageMenu(false,1,settingsPanel) || !usageMenu(true,1,"mat-mdc-menu-panel") ||
            usageMenu(false,1,"other-desktop-settings-menu") || usageMenu(false,1,null) ||
            usageMenu(false,1,"mat-mdc-menu-panel model-picker") ||
            usageMenu(false,2,settingsPanel) || usageMenu(true,2,settingsPanel) || usageMenu(true,0,null))
            throw new Exception("Only a unique settings menu may be reused for the quota check.");
        if (!sameTurn(false,"","",false,"","") || !sameTurn(true,"q","r",true,"q","r") ||
            sameTurn(true,"q","r",true,"","") || sameTurn(true,"q","r",false,"q","r") ||
            sameTurn(true,"q","r",true,"q","") || sameTurn(true,"q","r",true,"different","r"))
            throw new Exception("A partial or changed task was accepted after quota refresh.");
        var usageReady=(Func<string[],bool>)Delegate.CreateDelegate(typeof(Func<string[],bool>),
            method.DeclaringType.GetMethod("UsageReady",flags));
        if (usageReady(new[]{"用量限额"}) || usageReady(new[]{"用量限额","每周限额"}) ||
            usageReady(new[]{"已使用 2%"}) || !usageReady(new[]{"用量限额","已使用 2%","每周限额","已使用 1%"}) ||
            !usageReady(new[]{"Usage limits","51％ remaining"}))
            throw new Exception("A quota heading must not be mistaken for a loaded reading.");
        var emptyForUsage=(Func<string,bool,bool,string,bool>)Delegate.CreateDelegate(
            typeof(Func<string,bool,bool,string,bool>),method.DeclaringType.GetMethod("UsageEditorEmpty",flags));
        if (!emptyForUsage("描述任务",true,true,emptyEditor) || !emptyForUsage("接着提问",false,false,emptyEditor) ||
            emptyForUsage("描述任务",true,true,filledEditor) || emptyForUsage("接着提问",true,false,emptyEditor) ||
            emptyForUsage("我的草稿",false,true,emptyEditor) || emptyForUsage("草稿",true,true,emptyEditor))
            throw new Exception("Quota navigation must protect real drafts.");
        Func<bool> noScan=delegate { throw new Exception("Unexpected attachment scan."); };
        var editorDraft=(Func<string,bool,bool,string,Func<bool>,Func<bool>,bool>)Delegate.CreateDelegate(
            typeof(Func<string,bool,bool,string,Func<bool>,Func<bool>,bool>),
            method.DeclaringType.GetMethod("EditorHasDraft",flags));
        // A busy editor exposes Stop instead of Send: an unknown suggestion
        // alone must not cut the background turn short. Typing the same text
        // or attaching a file still blocks navigation and new submissions.
        foreach (bool isTask in new[]{true,false})
        {
            if (editorDraft(suggestion,false,isTask,emptyEditor,()=>false,
                            ()=>hint(suggestion,emptyEditor,false,separateRows,true,false)) ||
                !editorDraft(suggestion,false,isTask,emptyEditor,()=>true,
                            ()=>hint(suggestion,emptyEditor,false,separateRows,true,true)) ||
                !editorDraft(suggestion,false,isTask,filledEditor,noScan,noScan) ||
                !editorDraft(suggestion,true,isTask,emptyEditor,noScan,noScan) ||
                !editorDraft(suggestion,false,isTask,emptyEditor,()=>false,()=>false) ||
                !editorDraft("接着提问",false,isTask,filledEditor,noScan,noScan) ||
                !editorDraft("接着提问",false,isTask,emptyEditor,()=>true,noScan) ||
                !editorDraft("",false,isTask,emptyEditor,()=>true,noScan) ||
                editorDraft("",false,isTask,emptyEditor,()=>false,noScan))
                throw new Exception("An empty busy editor was confused with an unsent draft or attachment.");
        }
        foreach (string label in new[]{"描述任务","描述任務","Describe a task","Describe your task"})
            if (draft(label,false,true,null,noScan) || !draft(label,true,true,emptyEditor,noScan) ||
                !draft(label,false,false,emptyEditor,noScan))
                throw new Exception("Task placeholder or real draft misclassified.");
        foreach (string label in new[]{"接着提问","接著提問","Ask a follow-up","Ask a follow up"})
        {
            if (draft(label,false,true,null,noScan) || !draft(label,true,true,emptyEditor,noScan) ||
                draft(label,false,false,emptyEditor,()=>false))
                throw new Exception("Empty follow-up prompt misclassified.");
            if (!draft(label,true,false,emptyEditor,noScan) || !draft(label,false,false,filledEditor,noScan) ||
                !draft(label,false,false,null,noScan) || !draft(label,false,false,"ql-blank-disabled",noScan) ||
                !draft(label,false,false,emptyEditor,()=>true) || !draft(label,false,false,emptyEditor,null))
                throw new Exception("Unverified or attached follow-up draft was ignored.");
        }
        if (!draft("接着提问 ",false,true,null,noScan) || !draft("my draft",false,true,null,noScan) ||
            !draft("接着提问 ",false,false,emptyEditor,noScan) || !draft("我的草稿",false,false,emptyEditor,noScan) ||
            draft("问问 Gemini",false,false,emptyEditor,noScan) || draft("",false,false,null,noScan))
            throw new Exception("Unrecognized draft.");
        var matches=(Func<string,string,bool,string,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,bool,string,bool>),method.DeclaringType.GetMethod("DraftMatches",flags));
        if (!matches("接着提问","接着提问\n",true,filledEditor) ||
            matches("接着提问","接着提问\n",false,emptyEditor) || matches("接着提问","接着提问",true,emptyEditor) ||
            matches("接着提问","接着提问",false,filledEditor) || matches("接着提问","接着提问 ",true,filledEditor))
            throw new Exception("A placeholder or changed editor confirmed draft restoration.");
        var simple=(Func<string,bool>)Delegate.CreateDelegate(typeof(Func<string,bool>),
            method.DeclaringType.GetMethod("SimpleDraft",flags));
        if (!simple("待办事项") || !simple("one\ntwo") || simple(" ") ||
            simple("file\ufffc") || simple("ending\n") || simple(new string('x',12001)))
            throw new Exception("Unsafe draft preservation.");
        var own=(Func<string,string,string,string,bool,bool,bool,bool,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,string,string,bool,bool,bool,bool,bool>),
            method.DeclaringType.GetMethod("OwnTaskDraft",flags));
        string task="[GCX/0123456789abcdef] 你是本地项目的规划和验收者。仅处理本轮用户目标。";
        var empty=(Func<System.Collections.Generic.IEnumerable<string>,bool>)Delegate.CreateDelegate(
            typeof(Func<System.Collections.Generic.IEnumerable<string>,bool>),
            method.DeclaringType.GetMethod("EmptyShell",flags));
        string bar="app://bundle/src/top_bar/top_bar.html";
        if (!empty(new string[0]) || !empty(new[]{bar,"about:blank"}) ||
            empty(new[]{bar,"https://gemini.google.com/app/123"}) ||
            empty(new[]{bar,"https://accounts.google.com/"}) || empty(new[]{""}))
            throw new Exception("Only an empty Gemini shell may be refreshed on launch.");
        var frame=(Func<string,string,bool,string,string,string,string,bool>)Delegate.CreateDelegate(
            typeof(Func<string,string,bool,string,string,string,string,bool>),
            method.DeclaringType.GetMethod("MatchesTaskFrame",flags));
        string probe="GCX 连接测试，请只回复 READY 0123456789abcdef";
        if (!frame(probe,probe,true,null,"","q","q") ||
            frame(probe,probe,false,null,"","q","q") ||
            frame(probe,probe,true,null,"",null,"q") ||
            frame(probe,probe,true,null,"","q-undefined","q-undefined") ||
            frame(probe,probe,true,null,"","q","other") ||
            frame(probe,probe+" changed",true,null,"","q","q") ||
            frame(probe,probe,true,"id","id","q","q"))
            throw new Exception("Connection probe repaint did not require the original busy question.");
        // No response text is needed to repaint a known frame. It may be
        // empty or contain the previous turn's syntactically complete JSON.
        if (!frame(task,task,true,null,"",null,"q") ||
            !frame(task,task,false,"old","old","q","q") ||
            !frame(task,task,false,"new","new",null,"q") ||
            frame(task,task,false,null,"new","q","q") ||
            frame(task,task,false,"","","q","q") ||
            frame(task,task,false,"old","new","q","q") ||
            frame(task,task,true,"old","new","q","q") ||
            frame(task,task,true,null,"","q","different") ||
            frame(task,task+" changed",true,null,"","q","q") ||
            frame("ordinary","ordinary",true,null,"","q","q") ||
            frame("[GCX/]","[GCX/]",true,null,"","q","q"))
            throw new Exception("Task repaint did not require the same observed question and response IDs.");
        if (!own(task,task,"answer","answer",true,false,false,false) ||
            own(task+" changed",task,"answer","answer",true,false,false,false) ||
            own(task,task,"answer","other",true,false,false,false) ||
            own(task,task,"answer","answer",false,false,false,false) ||
            own("用户自己的问题", "用户自己的问题", "answer", "answer", true,false,false,false))
            throw new Exception("GCX task draft ownership was not strict.");
        var replyId=(Func<string,string,Func<bool>,string>)Delegate.CreateDelegate(
            typeof(Func<string,string,Func<bool>,string>),method.DeclaringType.GetMethod("ReplyId",flags));
        string queryId="user-query-content-123", answerId="model-response-message-content-123";
        string imageId=replyId(queryId,"",()=>true);
        Func<bool> unexpectedScan=delegate { throw new Exception("Unexpected image scan."); };
        if (imageId!="generated-"+queryId || replyId(queryId,null,()=>true)!=imageId ||
            replyId("user-query-content-456","",()=>true)==imageId ||
            replyId(queryId,answerId,unexpectedScan)!=answerId || replyId(queryId,"",()=>false)!="" ||
            replyId("user-query-content-undefined","",unexpectedScan)!="" || replyId("","",unexpectedScan)!="")
            throw new Exception("Incorrect image-only turn ID.");
        var model=(Func<string,string>)Delegate.CreateDelegate(typeof(Func<string,string>),
            method.DeclaringType.GetMethod("Model",flags));
        var awaitPicker=(Func<Func<string>,Action,Action<int>,string>)Delegate.CreateDelegate(
            typeof(Func<Func<string>,Action,Action<int>,string>),method.DeclaringType.GetMethod("AwaitTaskModel",flags));
        int samples=0,paints=0;
        if (awaitPicker(()=>++samples<7 ? "" : "Neon",()=>paints++,ms=>{})!="Neon" ||
            samples!=7 || paints!=2 || awaitPicker(()=>"Carbon",()=>paints++,ms=>{})!="Carbon" || paints!=2)
            throw new Exception("A delayed model picker should be sampled again without selecting a model.");
        samples=0;
        try { awaitPicker(()=>{samples++;return "";},()=>{},ms=>{}); throw new Exception("Accepted an absent model."); }
        catch(Exception e) { if (samples!=12 || !e.Message.StartsWith("The selected Gemini model")) throw; }
        if(model("打开模式选择器，当前模式为“Neon”")!="Neon" ||
           model("日常帮助 Helium 新")!="Helium" || model("代码和复杂工作 Carbon")!="Carbon" ||
           model("Neon-X")!="" || model("Neon Carbon")!="" || model("Auto")!="")
            throw new Exception("Model label incorrectly matched.");
        var chatModel=(Func<string,string>)Delegate.CreateDelegate(typeof(Func<string,string>),
            method.DeclaringType.GetMethod("ChatModel",flags));
        if(chatModel("打开模式选择器，当前模式为“自动”")!="Auto" ||
           chatModel("自动 根据需求调整回答")!="Auto" || chatModel("Open mode selector, Auto")!="Auto" ||
           chatModel("已选中 日常帮助 Helium")!="Helium" || chatModel("Auto Carbon")!="" ||
           chatModel("Auto-X")!="" || chatModel("更深入的分析 Neon")!="Neon")
            throw new Exception("Chat model label incorrectly matched.");
        var activity=(Func<string,string>)Delegate.CreateDelegate(typeof(Func<string,string>),
            method.DeclaringType.GetMethod("PublicActivity",flags));
        if (activity("思考中…")!="thinking" || activity("Searching the web...")!="search" ||
            activity("正在生成图片")!="image" || activity("Running code")!="code" ||
            activity("Analyzing files")!="file" || activity("请生成图片")!="" ||
            activity("Show thinking")!="" || activity("Thinking about a prompt")!="")
            throw new Exception("Unexpected public activity label.");
        int finds=0, fills=0, checks=0, clicks=0, frames=0;
        Action<int> wait=delegate {};
        Action refresh=()=>frames++;
        Func<Action> editor=()=>new Action(()=>fills++);
        Func<Action> send=()=>new Action(()=>clicks++);
        deliver(delegate {
            if (++finds==1) throw Missing();
            return editor();
        }, delegate {
            if (++checks==1) throw Missing();
            return checks==2 ? null : send();
        },refresh,wait);
        if (finds!=2 || fills!=1 || checks!=3 || frames!=0 || clicks!=1)
            throw new Exception("Stale editor recovery failed.");

        // An already available third frame must not depend on moving the
        // window. A failed move here used to strand the completed report.
        checks=fills=clicks=0;
        deliver(editor,()=>++checks==3 ? send() : null,
            ()=>{ throw new InvalidOperationException("background unavailable"); },wait);
        if (checks!=3 || fills!=1 || clicks!=1)
            throw new Exception("A ready draft was disrupted by a repaint.");

        // Minimized renderer acknowledged SetValue but published neither
        // the draft nor the Send button until it got another frame.
        foreach (int needed in new int[] {0,1,2})
        {
            fills=clicks=frames=0;
            string pending="",visible="";
            deliver(()=>new Action(delegate {
                fills++;
                pending="test-only";
                if(needed==0) visible=pending;
                throw Missing();
            }),()=>visible=="test-only" ? send() : null,
            delegate { if (++frames>=needed) visible=pending; },wait);
            if(fills!=1 || frames!=needed || clicks!=1)
                throw new Exception("Delayed UIA must never retype or resubmit.");
        }

        fills=clicks=frames=0;
        try {
            deliver(editor,()=>null,refresh,wait);
            throw new Exception("Unverified draft submitted.");
        } catch(Exception ex) {
            if (!ex.Message.Contains("confirm the draft")) throw;
        }
        if(fills!=1 || clicks!=0 || frames!=2)
            throw new Exception("No bounded draft wait.");

        fills=clicks=frames=0;
        try {
            deliver(editor,()=>new Action(delegate { clicks++; throw Missing(); }),refresh,wait);
            throw new Exception("Uncertain click was ignored.");
        } catch(COMException) {}
        if(fills!=1 || clicks!=1 || frames!=0) throw new Exception("Repeated send.");

        finds=fills=clicks=0;
        try {
            deliver(delegate { finds++; throw Missing(); },send,refresh,wait);
        } catch(Exception ex) {
            if (!ex.Message.Contains("Nothing was sent")) throw;
        }
        if(finds!=3 || fills!=0 || clicks!=0) throw new Exception("No stale editor bound.");
        finds=0;
        try {
            deliver(delegate { finds++; throw new InvalidOperationException("draft"); },send,refresh,wait);
        } catch(InvalidOperationException) {}
        if(finds!=1 || clicks!=0) throw new Exception("A changed draft must stop delivery.");
    }
}
