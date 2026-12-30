using System;
using System.ComponentModel;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Windows.Forms;

// Leave selection, keyboard navigation, dismissal and accessibility to Windows.
// The tray also exists before the first WebView is created at sign-in.
sealed class TrayMenu : ContextMenuStrip
{
    public const string Graphite = "#222222 #f1f1f1 #b3b3b3 #8bc1ff #ffaaa3 #414141 #303030";
    readonly MenuPainter painter = new MenuPainter();
    readonly ToolStripSeparator rule = new ToolStripSeparator();
    public readonly ToolStripMenuItem OpenAction, QuitAction;
    Font menuFont;
    bool english;
    int currentDpi;

    [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(Point point, int flags);
    [DllImport("shcore.dll")] static extern int GetDpiForMonitor(IntPtr monitor, int type, out uint x, out uint y);

    public TrayMenu(EventHandler open, EventHandler quit)
    {
        ShowImageMargin = ShowCheckMargin = false;
        AutoSize = false;
        DropShadowEnabled = true;
        Renderer = painter;
        OpenAction = new ToolStripMenuItem("打开 GCX", null, open);
        QuitAction = new ToolStripMenuItem("退出 GCX", null, quit);
        Items.AddRange(new ToolStripItem[] { OpenAction, rule, QuitAction });
        foreach (ToolStripItem item in Items)
        {
            item.AutoSize = false;
            item.Margin = Padding.Empty;
            item.Padding = Padding.Empty;
        }
        Appearance(false, Graphite);
        Measure(96);
    }

    public bool Appearance(bool en, string colors)
    {
        if (String.IsNullOrEmpty(colors) || colors.Length != Graphite.Length) return false;
        string[] fields = colors.Split(' ');
        if (fields.Length != 7) return false;
        Color[] palette = new Color[fields.Length];
        for (int i=0; i<fields.Length; ++i)
        {
            int rgb;
            if (fields[i].Length != 7 || fields[i][0] != '#' ||
                !int.TryParse(fields[i].Substring(1), NumberStyles.AllowHexSpecifier,
                              CultureInfo.InvariantCulture, out rgb)) return false;
            palette[i] = Color.FromArgb(255, Color.FromArgb(rgb));
        }
        if (english != en)
        {
            english = en;
            OpenAction.Text = en ? "Open GCX" : "打开 GCX";
            QuitAction.Text = en ? "Quit GCX" : "退出 GCX";
            currentDpi = 0;
        }
        painter.Colors = palette;
        BackColor = palette[0];
        ForeColor = palette[1];
        Invalidate(true);
        return true;
    }

    protected override void OnOpening(CancelEventArgs e)
    {
        int dpi = 96;
        try
        {
            uint x, y;
            if (GetDpiForMonitor(MonitorFromPoint(Cursor.Position, 2), 0, out x, out y) == 0)
                dpi = (int)x;
        }
        catch (DllNotFoundException) {}
        catch (EntryPointNotFoundException) {}
        Measure(dpi);
        base.OnOpening(e);
    }

    // Size in logical pixels on the screen containing the notification icon.
    internal void Measure(int dpi)
    {
        if (currentDpi == dpi) return;
        currentDpi = dpi;
        painter.Scale = Math.Max(1f, dpi/96f);
        SuspendLayout();
        try
        {
            var old = menuFont;
            menuFont = new Font(english ? "Segoe UI" : "Microsoft YaHei UI",
                                14f * painter.Scale, FontStyle.Regular, GraphicsUnit.Pixel);
            Font = menuFont;
            if (old != null) old.Dispose();
            int pad = painter.Px(4), gap = painter.Px(5);
            int height = painter.Px(33);
            // Measure both labels with the same typography used to draw them.
            int width;
            using (var g = Graphics.FromHwnd(IntPtr.Zero))
            using (var format = StringFormat.GenericTypographic)
            {
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
                float widest = Math.Max(g.MeasureString(OpenAction.Text, Font, PointF.Empty, format).Width,
                                        g.MeasureString(QuitAction.Text, Font, PointF.Empty, format).Width);
                width = painter.LabelLeft + (int)Math.Ceiling(widest) + painter.Inset;
            }
            // ToolStripDropDownMenu reserves its own top/bottom insets, but
            // lays out command rows from x=0. Put the gutter on the items.
            OpenAction.Margin = new Padding(pad,Math.Max(0,pad-Padding.Top),pad,0);
            QuitAction.Margin = new Padding(pad,0,pad,Math.Max(0,pad-Padding.Bottom));
            OpenAction.Size = QuitAction.Size = new Size(width, height);
            rule.Size = new Size(width, gap);
            Size = new Size(width + 2*pad, 2*height + gap + 2*pad);
            using (var border = MenuPainter.Round(new RectangleF(0,0,Width,Height),painter.Radius))
                Region = new Region(border);
        }
        finally { ResumeLayout(true); }
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (disposing && menuFont != null) { menuFont.Dispose(); menuFont = null; }
    }

    sealed class MenuPainter : ToolStripRenderer
    {
        public float Scale = 1;
        public Color[] Colors;
        public int Radius { get { return Px(10); } }
        public int Inset { get { return Px(12); } }
        const float IconUnits = 15f;
        public float IconSize { get { return IconUnits * Scale; } }
        public int LabelLeft { get { return Inset + Px(IconUnits + 8); } }
        public int Px(float n) { return (int)Math.Round(n * Scale, MidpointRounding.AwayFromZero); }
        static Color Blend(Color a, Color b, int percent)
        {
            return Color.FromArgb(a.R+(b.R-a.R)*percent/100, a.G+(b.G-a.G)*percent/100,
                                  a.B+(b.B-a.B)*percent/100);
        }
        public static GraphicsPath Round(RectangleF box, float radius)
        {
            float d = 2 * radius;
            var path = new GraphicsPath();
            path.AddArc(box.Left,box.Top,d,d,180,90);
            path.AddArc(box.Right-d,box.Top,d,d,270,90);
            path.AddArc(box.Right-d,box.Bottom-d,d,d,0,90);
            path.AddArc(box.Left,box.Bottom-d,d,d,90,90);
            path.CloseFigure();
            return path;
        }
        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            e.Graphics.Clear(SystemInformation.HighContrast ? SystemColors.Menu : Colors[0]);
        }
        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float stroke = Math.Max(1, Scale*.75f);
            using (var pen = new Pen(SystemInformation.HighContrast ? SystemColors.MenuText : Colors[5],stroke))
            using (var shape = Round(new RectangleF(stroke/2,stroke/2,e.ToolStrip.Width-stroke,
                                                     e.ToolStrip.Height-stroke), Radius-stroke/2))
                g.DrawPath(pen,shape);
        }
        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e)
        {
            int side = Px(9);
            using (var pen = new Pen(SystemInformation.HighContrast ? SystemColors.MenuText :
                                      Blend(Colors[0], Colors[5], 85)))
                e.Graphics.DrawLine(pen,side,e.Item.Height/2,e.Item.Width-side-1,e.Item.Height/2);
        }
        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            if (!e.Item.Selected && !e.Item.Pressed) return;
            bool quit = e.Item == ((TrayMenu)e.ToolStrip).QuitAction;
            Color fill = quit ? Blend(Colors[0], Colors[4], 13) : Blend(Colors[6],Colors[3],6);
            if (e.Item.Pressed) fill = Blend(fill, quit ? Colors[4] : Colors[3], 10);
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using (var brush = new SolidBrush(SystemInformation.HighContrast ? SystemColors.Highlight : fill))
            using (var shape = Round(new RectangleF(0,0,e.Item.Width,e.Item.Height),Px(6)))
                e.Graphics.FillPath(brush,shape);
        }
        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e)
        {
            bool quit = e.Item == ((TrayMenu)e.ToolStrip).QuitAction;
            bool hot = e.Item.Selected || e.Item.Pressed;
            Color text = quit && hot ? Colors[4] : Colors[1];
            Color glyph = quit ? (hot ? Colors[4] : Colors[2]) : Colors[3];
            if (SystemInformation.HighContrast)
                text = glyph = hot ? SystemColors.HighlightText : SystemColors.MenuText;

            var g = e.Graphics;
            var saved = g.Save();
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TranslateTransform(Inset, (e.Item.Height - IconSize)/2);
            g.ScaleTransform(IconSize/20f,IconSize/20f);
            using (var pen = new Pen(glyph,1.6f) {StartCap=LineCap.Round,EndCap=LineCap.Round,LineJoin=LineJoin.Round})
            {
                if (quit)
                {
                    g.DrawArc(pen,3,3,14,14,-53,286);
                    g.DrawLine(pen,10,2,10,9);
                }
                else
                {
                    using (var window = Round(new RectangleF(2,3,16,14),2.6f))
                        g.DrawPath(pen,window);
                    g.DrawLine(pen,2,7.5f,18,7.5f);
                    g.DrawLine(pen,7.5f,8,7.5f,16);
                }
            }
            g.Restore(saved);
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
            using (var brush = new SolidBrush(text))
            using (var format = StringFormat.GenericTypographic)
            {
                format.LineAlignment = StringAlignment.Center;
                format.FormatFlags |= StringFormatFlags.NoWrap;
                g.DrawString(e.Item.Text,e.Item.Font,brush,
                    new RectangleF(LabelLeft,0,e.Item.Width-LabelLeft,e.Item.Height),format);
            }
        }
    }
}
