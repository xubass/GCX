// A minimized Chromium window can stop refreshing its accessibility tree.
// Resume only the verified Gemini window at the outer screen edge, leaving
// its content outside the desktop. No application gets keyboard activation.
using System;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

internal sealed class BackgroundWindow : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    internal struct Rect { public int left,top,right,bottom; }
    [StructLayout(LayoutKind.Sequential)]
    struct Placement
    {
        public int size,flags,show,minX,minY,maxX,maxY;
        public Rect normal;
    }
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window,out uint process);
    [DllImport("user32.dll")] static extern bool GetWindowPlacement(IntPtr window,ref Placement p);
    [DllImport("user32.dll")] static extern bool SetWindowPlacement(IntPtr window,ref Placement p);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window,out Rect rect);
    [DllImport("user32.dll")] static extern bool ClientToScreen(IntPtr window,ref System.Drawing.Point point);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr window,IntPtr after,int x,int y,int w,int h,uint flags);
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr window,int index);
    [DllImport("user32.dll")] internal static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    const int NoActivate=4, MinimizeWithoutActivation=7;
    const uint NoMoveSizeOrActivation=1|2|16|512;
    const uint PositionOnly=1|4|16|512;
    readonly IntPtr window;
    readonly uint pid;
    Placement saved;
    Rect previous;
    bool changed, minimized, refreshing;
    int edge;
    internal bool Active {get {return changed;}}

    BackgroundWindow(IntPtr window)
    {
        this.window=window;
        GetWindowThreadProcessId(window,out pid);
    }

    static Exception Unavailable()
    {
        return new InvalidOperationException("Gemini could not open in the background. Nothing was sent.");
    }

    public static BackgroundWindow Prepare(IntPtr window, bool covered=false)
    {
        var state=new BackgroundWindow(window);
        try { state.Begin(covered); return state; }
        catch { state.Dispose(); throw; }
    }

    bool SameWindow()
    {
        uint current;
        return pid!=0 && GetWindowThreadProcessId(window,out current)!=0 && current==pid;
    }

    internal static Rect AtEdge(Rect original,int right,int top)
    {
        // Windows re-centers fully off-screen placements. Keep only the
        // outermost frame pixel on the monitor, outside the client area.
        int width=Math.Max(700,original.right-original.left);
        int height=Math.Max(480,original.bottom-original.top);
        return new Rect {left=right-1,top=top+24,right=right-1+width,bottom=top+24+height};
    }
    void Begin(bool covered)
    {
        minimized=IsIconic(window);
        if (!minimized && (!covered || GetForegroundWindow()==window)) return;
        saved.size=Marshal.SizeOf(typeof(Placement));
        if (!GetWindowPlacement(window,ref saved) || !SameWindow() || GetForegroundWindow()==window ||
            (GetWindowLong(window,-20)&8)!=0) throw Unavailable();
        var screen=Screen.AllScreens.OrderByDescending(s=>s.Bounds.Right).First();
        edge=screen.Bounds.Right;
        if (!minimized)
        {
            // A completely covered Electron window can stop updating UIA.
            // Only nudge a normal window after a stale read, without raising it.
            if (saved.show!=1 || !GetWindowRect(window,out previous)) return;
            changed=true;
            if (!SetWindowPos(window,IntPtr.Zero,edge-1,screen.Bounds.Top+24,0,0,PositionOnly))
                throw Unavailable();
            Thread.Sleep(380);
            EnsureBackground();
            return;
        }
        var staged=saved;
        staged.normal=AtEdge(saved.normal,edge,screen.Bounds.Top);
        staged.flags=0;
        staged.show=MinimizeWithoutActivation;
        if (!IsIconic(window)) throw Unavailable();
        changed=true;
        if (!SetWindowPlacement(window,ref staged)) throw Unavailable();
        var pending=staged;
        if (!GetWindowPlacement(window,ref pending) || pending.normal.left<edge-1 || !IsIconic(window))
            throw Unavailable();
        staged.show=NoActivate;
        if (!SetWindowPlacement(window,ref staged)) throw Unavailable();
        SetWindowPos(window,new IntPtr(1),0,0,0,0,NoMoveSizeOrActivation);
        Thread.Sleep(350);
        EnsureBackground();
    }
    public void EnsureBackground()
    {
        if (!changed) return;
        // Placement and client origin are published separately during a
        // Chromium resize. Wait for both without moving or activating it.
        for (int i=0;i<7;i++)
        {
            if (!SameWindow() || GetForegroundWindow()==window) throw Unavailable();
            Rect actual;
            var origin=new System.Drawing.Point();
            if (!IsIconic(window) && GetWindowRect(window,out actual) && actual.left>=edge-1 &&
                ClientToScreen(window,ref origin) && origin.X>=edge) return;
            if (i<6) Thread.Sleep(60);
        }
        throw Unavailable();
    }
    // Occluded Chromium may publish just one accessibility frame before it
    // suspends again. Refresh the *already hidden* window, never its controls.
    public void Refresh()
    {
        if (!changed) return;
        EnsureBackground();
        var current=saved;
        if (!GetWindowPlacement(window,ref current) || current.normal.left<edge-1)
            throw Unavailable();
        current.flags=0;
        current.show=MinimizeWithoutActivation;
        refreshing=true;
        if (!SetWindowPlacement(window,ref current)) throw Unavailable();
        Thread.Sleep(120);
        if (!SameWindow() || !IsIconic(window) || GetForegroundWindow()==window)
            throw Unavailable();
        current.show=NoActivate;
        if (!SetWindowPlacement(window,ref current)) throw Unavailable();
        refreshing=false;
        SetWindowPos(window,new IntPtr(1),0,0,0,0,NoMoveSizeOrActivation);
        Thread.Sleep(300);
        EnsureBackground();
    }

    // A pipe keeps the window in this state only while the router reads its
    // reply. EOF, shutdown, manual selection or timeout all end the lease.
    public void Hold()
    {
        if (!changed) return;
        var done=new ManualResetEventSlim(false);
        int requested=0;
        var reader=new Thread(delegate()
        {
            try
            {
                while (Console.ReadLine()=="refresh")
                    Interlocked.Exchange(ref requested,1);
            }
            catch (System.IO.IOException) { }
            finally { done.Set(); }
        });
        reader.IsBackground=true;
        reader.Start();
        var time=System.Diagnostics.Stopwatch.StartNew();
        while (!done.Wait(90) && time.ElapsedMilliseconds<310000 && SameWindow()
               && GetForegroundWindow()!=window && !IsIconic(window))
        {
            if (Interlocked.Exchange(ref requested,0)!=0)
            {
                try { Refresh(); }
                catch (InvalidOperationException) { break; }
            }
        }
    }
    public void Dispose()
    {
        if (!changed) return;
        changed=false;
        if (!SameWindow()) return;
        if (!minimized && !IsIconic(window) &&
            SetWindowPos(window,IntPtr.Zero,previous.left,previous.top,0,0,PositionOnly)) return;
        bool hide=GetForegroundWindow()!=window && (minimized || (!refreshing && IsIconic(window)));
        if (hide && !IsIconic(window))
        {
            // Minimize at the edge first. Never animate a restored window
            // through the middle of the desktop during cleanup.
            var current=saved;
            if (GetWindowPlacement(window,ref current))
            {
                current.show=MinimizeWithoutActivation;
                SetWindowPlacement(window,ref current);
            }
        }
        saved.show=hide ? MinimizeWithoutActivation : NoActivate;
        if (!SetWindowPlacement(window,ref saved) && SameWindow())
            SetWindowPlacement(window,ref saved);
    }
}
