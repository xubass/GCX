// Read Gemini's quota in the background and return to the same conversation.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Automation;
using AutomationElement = NativeUI.IUIAutomationElement;

partial class GeminiWindow
{
    static readonly Regex UsageTitle = new Regex(
        @"^(?:Gemini\s*)?(?:用量限[额制額]|使用(?:情[况況]|量)?(?:上限|限[额制額])|用量上限|使用情[况況]|使用量|Usage(?: limits?)?)$",
        RegexOptions.IgnoreCase);
    static readonly Regex UsageField = new Regex(
        @"(?:\d\s*[%％]|[每本][周週]|[会會][话話]|工作階段|5[\s-]*(?:小[时時]|h)|重置|重設|刷新|重新[计計]|week|session|reset|\b(?:used|consumed|remaining|left|available)\b|已用|已使用|已消耗|剩[余餘]|可用|还剩|還剩)",
        RegexOptions.IgnoreCase);
    static readonly Regex UsagePercent = new Regex(@"\d\s*[%％]");
    static readonly Regex SettingsTitle = new Regex(
        @"^(?:打开|開啟|Open )?(?:Gemini\s*)?(?:设[置定]|設[置定]|Settings)(?:和帮助|及帮助|与帮助|和說明|與說明| (?:and|&) help)?(?:菜单|選單| menu)?$",
        RegexOptions.IgnoreCase);

    static NativeUI.IUIAutomationExpandCollapsePattern SettingsMenu(AutomationElement doc)
    {
        var buttons=Under(doc,Is(ControlType.Button),AutomationElementIdentifiers.NameProperty,
            AutomationElementIdentifiers.ClassNameProperty).Where(e=>SettingsTitle.IsMatch((e.CachedName??"").Trim())
                && (e.CachedClassName??"").Split(' ').Contains("mat-mdc-menu-trigger")).Take(2).ToArray();
        if (buttons.Length!=1 || buttons[0].CurrentIsEnabled==0) return null;
        return buttons[0].GetCurrentPattern(ExpandCollapsePattern.Pattern.Id) as NativeUI.IUIAutomationExpandCollapsePattern;
    }

    internal static bool UsageEditorEmpty(string text, bool send, bool task, string classes)
    {
        // Ignore a spurious enabled task button only for a verified blank
        // placeholder. A blank marker alone never overrides arbitrary text.
        return (!send || (task && BlankEditor(classes))) &&
            !HasDraft(text,false,task,classes,()=>false);
    }

    static string UsageBlocked(AutomationElement doc, string chat, out View v)
    {
        v=new View(doc);
        if (v.chat!=chat || v.editor.CurrentIsEnabled==0) return "deferred";
        if (v.busy || v.stopCount!=0) return "generating";
        if (chat!=Home(chat) && (v.query==null || v.last=="")) return "deferred";
        if (Temporary(doc)) return "temporary";
        if (HasExtras(doc,v)) return "draft";
        if (v.draft && !UsageEditorEmpty(v.editorText,v.send!=null,v.taskMode,v.editor.CachedClassName))
        {
            // A just-restored renderer briefly exposes a loading hint as
            // the value of an empty editor. Wait for a normal placeholder.
            return v.send==null && BlankEditor(v.editor.CachedClassName) ? "deferred" : "draft";
        }
        return EditorUnchanged(v,v.editorText) && Chat(doc)==chat ? "" : "deferred";
    }

    static readonly Regex UsageUrl = new Regex(
        @"^(https://gemini\.google\.com/(?:u/\d+/)?)(?:settings(?:/usage(?:-limits)?)?|usage(?:-limits)?)/?(?:[?#].*)?$");

    static bool UsagePage(string url)
    {
        return UsageUrl.IsMatch(url);
    }

    static List<AutomationElement> UsagePanels(AutomationElement doc, bool page)
    {
        var dialog=client.CreatePropertyCondition(30101,"dialog");
        var types=client.CreateOrCondition(Is(ControlType.Group),Is(ControlType.Pane));
        var panels=Under(doc,types,AutomationElementIdentifiers.ClassNameProperty)
            .Where(e=>Regex.IsMatch(e.CachedClassName??"", @"(?:^|\s)(?:mat-mdc-dialog-container|usage-limits?(?:-container|-dialog|-panel)?|usage-settings|quota-dialog)(?:\s|$)"))
            .Concat(Under(doc,dialog)).ToList();
        if (page && panels.Count==0) panels.Add(doc);
        return panels;
    }

    internal static bool UsageReady(string[] fields)
    {
        // The title is painted before the account request completes. Returning
        // on that first frame would immediately navigate away from the numbers.
        return fields.Any(n=>UsageTitle.IsMatch(n)) && fields.Any(n=>UsagePercent.IsMatch(n));
    }

    static string[] UsageValues(AutomationElement doc, bool page)
    {
        foreach (var panel in UsagePanels(doc,page))
        {
            var fields=UsageFields(panel).ToList();
            string title=(panel.CurrentName??"").Trim();
            if (UsageTitle.IsMatch(title)) fields.Insert(0,title);
            var values=fields.Where(n=>UsageField.IsMatch(n) || UsageTitle.IsMatch(n)).Take(24).ToArray();
            if (UsageReady(values)) return values;
        }
        return null;
    }

    static AutomationElement UsageDocument(IntPtr hwnd)
    {
        var win=client.ElementFromHandle(hwnd);
        var docs=Under(win,Is(ControlType.Document)).Where(e=>{
            string url=ValueOf(e);
            return UsagePage(url) || ChatUrl.IsMatch(url);
        }).Take(2).ToArray();
        return docs.Length==1 ? docs[0] : null;
    }

    static AutomationElement ReturnLink(AutomationElement doc, string chat)
    {
        // Use the same unique, non-transcript navigation links as reconnect.
        // On /app the return target is New chat, never a project's task URL.
        var home=Home(chat);
        return NavigationLink(doc,home,chat==home ? null : chat);
    }

    // An empty home page is a valid origin of a quota check, but never a
    // saved project destination for the reconnect operation.
    internal static bool UsageOriginMatches(string page, string target)
    {
        if (String.IsNullOrEmpty(page) || String.IsNullOrEmpty(target) ||
            !ChatUrl.IsMatch(target) || target.Contains("?") || target.EndsWith("/")) return false;
        // Include the exact optional /u/N route. Never infer an account from
        // a conversation title, the first sidebar link or a default profile.
        var route=UsageUrl.Match(page);
        return route.Success && Home(target)==route.Groups[1].Value+"app";
    }

    internal static bool SameUsageAccount(string page, string target)
    {
        return UsageOriginMatches(page,target) && target!=Home(target);
    }

    // Only a connection to a saved chat may leave an already open limits
    // page. Reading a quota by itself never takes ownership of that page.
    static object ResumeUsageChat(string target, bool work)
    {
        var hwnd=Windows().Single();
        var doc=UsageDocument(hwnd);
        var page=doc==null ? "" : ValueOf(doc);
        if ((!work && !IsIconic(hwnd)) || Cloaked(hwnd) || !SameUsageAccount(page,target) ||
            UsageValues(doc,true)==null) return new {opened=false};
        // Relaunching from the tray can reopen the limits page in a normal
        // window. Wait for the user to leave it before restoring a saved task.
        if (GetForegroundWindow()==hwnd) return new {opened=false,occupied=work};
        background=BackgroundWindow.Prepare(hwnd,work);
        if (!background.Active) return new {opened=false};
        for (int i=0;i<12;i++)
        {
            if (i>0) Thread.Sleep(180);
            if (i==5) background.Refresh();
            background.EnsureBackground();
            doc=UsageDocument(hwnd);
            if (doc==null) continue;
            if (ValueOf(doc)!=page) break;
            var link=ReturnLink(doc,target);
            if (link==null) continue;
            var action=link.GetCurrentPattern(InvokePattern.Pattern.Id) as NativeUI.IUIAutomationInvokePattern;
            if (action==null || UsageValues(doc,true)==null || ValueOf(doc)!=page ||
                Chat(link)!=target || Windows().Single()!=hwnd || GetForegroundWindow()==hwnd ||
                client.AutoSetFocus!=0) break;
            InvokeUsageControl(action,background);
            return new {opened=true,background=background.Active};
        }
        return new {opened=false};
    }

    static void InvokeUsageControl(NativeUI.IUIAutomationInvokePattern invoke, BackgroundWindow guard)
    {
        guard.EnsureBackground();
        try { invoke.Invoke(); }
        catch (Exception e)
        {
            // Replacing the route can invalidate the clicked COM element
            // before Invoke returns. Observe the destination, never click twice.
            if (!Stale(e)) throw;
        }
    }

    internal static bool UsageMenuMatches(bool openedHere, int count, string classes)
    {
        // A pre-existing menu must belong to the Gemini desktop settings
        // trigger. An unrelated popover can have an identically labelled item.
        return count==1 && (openedHere || (classes??"").Split((char[])null,
            StringSplitOptions.RemoveEmptyEntries).Contains("desktop-settings-menu"));
    }

    static bool OpenUsage(AutomationElement doc, View origin, BackgroundWindow guard, out bool reused)
    {
        reused=false;
        string chat=origin.chat;
        var menu=SettingsMenu(doc);
        if (menu==null) return false;
        var state=(ExpandCollapseState)menu.CurrentExpandCollapseState;
        if (state!=ExpandCollapseState.Collapsed && state!=ExpandCollapseState.Expanded) return false;
        bool openedHere=state==ExpandCollapseState.Collapsed;
        if (openedHere && Under(doc,Is(ControlType.Menu)).Any()) return false;
        guard.EnsureBackground();
        bool invoked=false;
        try
        {
            if (openedHere) menu.Expand();
            for(int i=0;i<8;i++)
            {
                if (openedHere || i>0) Thread.Sleep(140);
                guard.EnsureBackground();
                if (Chat(doc)!=chat) break;
                var menus=Under(doc,Is(ControlType.Menu)).Take(2).ToArray();
                if (UsageMenuMatches(openedHere,menus.Length,menus.Length==1 ? menus[0].CurrentClassName : null))
                {
                    var items=Under(menus[0],client.CreateOrCondition(Is(ControlType.MenuItem),Is(ControlType.Button)),
                        AutomationElementIdentifiers.NameProperty);
                    var usage=items.Where(e=>UsageTitle.IsMatch((e.CachedName??"").Trim())).Take(2).ToArray();
                    if (usage.Length==1 && usage[0].CurrentIsEnabled!=0)
                    {
                        var invoke=usage[0].GetCurrentPattern(InvokePattern.Pattern.Id) as NativeUI.IUIAutomationInvokePattern;
                        if (invoke==null || Chat(doc)!=chat) return false;
                        // The editor, reply and return link can change while the
                        // menu is painting. Validate all three before leaving.
                        View latest;
                        if (UsageBlocked(doc,chat,out latest)!="" ||
                            !SameUsageTurn(origin.taskMode,origin.queryId,origin.last,
                                           latest.taskMode,latest.queryId,latest.last) ||
                            (ExpandCollapseState)menu.CurrentExpandCollapseState!=ExpandCollapseState.Expanded ||
                            ReturnLink(doc,chat)==null || Chat(doc)!=chat || client.AutoSetFocus!=0)
                            return false;
                        reused=!openedHere;
                        invoked=true;
                        InvokeUsageControl(invoke,guard);
                        return true;
                    }
                }
                if (i==3) guard.Refresh();
            }
            return false;
        }
        finally
        {
            // Never close a menu that was already open if the check failed.
            if (openedHere && !invoked && Chat(doc)==chat &&
                (ExpandCollapseState)menu.CurrentExpandCollapseState==ExpandCollapseState.Expanded)
            {
                guard.EnsureBackground();
                menu.Collapse();
            }
        }
    }

    static string[] WaitForUsage(IntPtr hwnd, string chat, BackgroundWindow guard)
    {
        var timer=System.Diagnostics.Stopwatch.StartNew();
        string[] last=null;
        for (int i=0;timer.ElapsedMilliseconds<6500;i++)
        {
            Thread.Sleep(150);
            guard.EnsureBackground();
            if (i==7 || i==16) guard.Refresh();
            try
            {
                var doc=UsageDocument(hwnd);
                if (doc==null) continue;
                string url=ValueOf(doc);
                bool page=UsagePage(url);
                if (page ? !UsageOriginMatches(url,chat) : Chat(doc)!=chat) return null;
                var fields=UsageValues(doc,page);
                if (fields==null) continue;
                // Let both rows settle if Chromium paints the periods separately.
                if (fields.Count(n=>UsagePercent.IsMatch(n))>=2 ||
                    (last!=null && fields.SequenceEqual(last))) return fields;
                last=fields;
            }
            catch (Exception e) { if (!Stale(e)) throw; }
        }
        return last;
    }

    static bool UsageDialogPresent(AutomationElement doc, BackgroundWindow guard, ref bool invoked)
    {
        foreach (var panel in UsagePanels(doc,false))
        {
            // Never invoke a generic Close button on the conversation.
            if (!UsageTitle.IsMatch((panel.CurrentName??"").Trim()) &&
                !UsageFields(panel).Any(n=>UsageTitle.IsMatch(n))) continue;
            if (invoked) return true;
            var buttons=Under(panel,Is(ControlType.Button),AutomationElementIdentifiers.NameProperty)
                .Where(e=>Regex.IsMatch((e.CachedName??"").Trim(),
                    @"^(?:关闭|關閉|Close|Dismiss|Done|完成|关闭对话框|關閉對話框)$",RegexOptions.IgnoreCase))
                .Where(e=>e.CurrentIsEnabled!=0).Take(2).ToArray();
            if (buttons.Length!=1) return true;
            var close=buttons[0].GetCurrentPattern(InvokePattern.Pattern.Id) as NativeUI.IUIAutomationInvokePattern;
            if (close==null) return true;
            invoked=true;
            InvokeUsageControl(close,guard);
            return true;
        }
        return false;
    }

    internal static bool SameUsageTurn(bool task, string queryId, string last,
                                       bool currentTask, string currentQueryId, string currentLast)
    {
        return task==currentTask && queryId==currentQueryId && last==currentLast;
    }

    static bool RestoreUsageOrigin(IntPtr hwnd, View origin, BackgroundWindow guard)
    {
        string chat=origin.chat;
        bool invoked=false;
        var timer=System.Diagnostics.Stopwatch.StartNew();
        for (int i=0;timer.ElapsedMilliseconds<6000;i++)
        {
            if (i>0) Thread.Sleep(150);
            guard.EnsureBackground();
            if (i==5 || i==14) guard.Refresh();
            try
            {
                var doc=UsageDocument(hwnd);
                if (doc==null) continue;
                if (Chat(doc)==chat)
                {
                    // A stale /app frame can precede the limits route. Neither
                    // that frame nor invoking Close proves we are back.
                    if (UsageDialogPresent(doc,guard,ref invoked) || (!invoked && i<5)) continue;
                    // The URL and editor can precede both the task indicator
                    // and the last reply. Do not freeze that partial frame
                    // by minimizing the renderer as soon as the editor appears.
                    if (!Under(doc,Is(ControlType.Edit),AutomationElementIdentifiers.NameProperty)
                        .Any(e=>Prompts.Any(p=>(e.CachedName??"").IndexOf(p,StringComparison.OrdinalIgnoreCase)>=0)))
                        continue;
                    var current=new View(doc);
                    if (current.chat==chat && !current.busy && current.editor.CurrentIsEnabled!=0 &&
                        (!origin.taskMode || CurrentModel(doc)!="") &&
                        SameUsageTurn(origin.taskMode,origin.queryId,origin.last,
                                      current.taskMode,current.queryId,current.last)) return true;
                    continue;
                }
                if (!UsageOriginMatches(ValueOf(doc),chat)) return false;
                if (invoked) continue;
                var link=ReturnLink(doc,chat);
                if (link==null) continue;
                var action=link.GetCurrentPattern(InvokePattern.Pattern.Id) as NativeUI.IUIAutomationInvokePattern;
                if (action==null || Chat(link)!=chat || !UsageOriginMatches(ValueOf(doc),chat)) continue;
                invoked=true;
                InvokeUsageControl(action,guard);
            }
            catch (Exception e) { if (!Stale(e)) throw; }
        }
        return false;
    }

    static object UsageNavigation(AutomationElement doc, IntPtr hwnd)
    {
        var chat=Chat(doc);
        if (GetForegroundWindow()==hwnd) return new {status="foreground"};
        if (chat=="" || Cloaked(hwnd)) return new {status="deferred"};
        View origin;
        string blocked=UsageBlocked(doc,chat,out origin);
        if (blocked!="") return new {status=blocked};
        using (var guard=BackgroundWindow.Prepare(hwnd,true))
        {
            doc=Document();
            if (!guard.Active || Chat(doc)!=chat || Windows().Single()!=hwnd)
                return new {status="deferred"};
            View ready;
            blocked=UsageBlocked(doc,chat,out ready);
            if (blocked!="") return new {status=blocked};
            if (!SameUsageTurn(origin.taskMode,origin.queryId,origin.last,ready.taskMode,ready.queryId,ready.last))
                return new {status="deferred"};
            bool reused;
            if (ReturnLink(doc,chat)==null) return new {status="closed",reason="return-link"};
            if (!OpenUsage(doc,ready,guard,out reused)) return new {status="closed",reason="settings-menu"};
            string[] fields;
            bool restored;
            try { fields=WaitForUsage(hwnd,chat,guard); }
            finally { restored=RestoreUsageOrigin(hwnd,ready,guard); }
            if (!restored) return new {status="restore",reused};
            if (fields==null) return new {status="unavailable",reused,restored};
            return new {status="panel",fields,reused,restored};
        }
    }

    static IEnumerable<string> UsageFields(AutomationElement panel)
    {
        var types=client.CreateOrCondition(Is(ControlType.Text),Is(ControlType.ProgressBar));
        foreach (var e in Under(panel,types,AutomationElementIdentifiers.ControlTypeProperty,
                                AutomationElementIdentifiers.NameProperty))
        {
            var name=(e.CachedName??"").Trim();
            if (name.Length>100) continue;
            if (e.CachedControlType==ControlType.ProgressBar.Id && !Regex.IsMatch(name,"[%％]"))
            {
                var range=e.GetCurrentPattern(RangeValuePattern.Pattern.Id) as NativeUI.IUIAutomationRangeValuePattern;
                if (range!=null && range.CurrentMinimum==0 && range.CurrentMaximum==100)
                    name+=" "+range.CurrentValue.ToString(CultureInfo.InvariantCulture)+"%";
            }
            yield return name;
        }
    }

    static object ReadUsage(bool sync)
    {
        var handles=Windows();
        if (handles.Count==0) return new {status="offline"};
        var hwnd=handles.Single();
        var doc=UsageDocument(hwnd);
        if (doc==null) return new {status="unavailable"};
        bool page=UsagePage(ValueOf(doc));
        // A page or dialog we found open belongs to the user. Only undo
        // navigation performed by this same operation under its window guard.
        var values=UsageValues(doc,page);
        if (values!=null) return new {status="panel",fields=values};
        if (page) return new {status="deferred"};
        if (!sync) return new {status="closed"};
        return UsageNavigation(doc,hwnd);
    }

}
