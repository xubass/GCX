// Run with an optional output directory to inspect the native drawings at each scale.
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Windows.Forms;

class TrayMenuChecks
{
    static void Expect(bool value, string check)
    {
        if (!value) throw new InvalidOperationException("Tray menu check failed: " + check);
    }

    static void Draw(TrayMenu menu, string path)
    {
        // DrawToBitmap renders the full bounding box. Apply the window's actual clip.
        using (var buffer = new Bitmap(menu.Width,menu.Height))
        using (var image = new Bitmap(menu.Width,menu.Height))
        {
            menu.DrawToBitmap(buffer,menu.ClientRectangle);
            using (var g = Graphics.FromImage(image))
            {
                g.Clip = menu.Region;
                g.DrawImageUnscaled(buffer,0,0);
            }
            if (path!=null) image.Save(path,ImageFormat.Png);
            Expect(image.GetPixel(0,0).A == 0 && image.GetPixel(menu.Width/2,menu.Height/2).A == 255,
                   "rounded clip");
        }
    }

    [STAThread]
    static void Main(string[] args)
    {
        Application.EnableVisualStyles();
        foreach (var style in new [] {
            "graphite|"+TrayMenu.Graphite,
            "cloud|#ffffff #202939 #4a586e #205bad #ac3135 #c8d2e0 #dae5f6",
            "midnight|#1b2740 #ebf1ff #bac9e5 #a2caff #ffa9ac #3a4a68 #2b3f64",
            "pine|#1b302a #e5f5ec #b5cfc2 #93ddce #ffaea4 #3e594e #2a483d",
            "paper|#fffcf6 #392d23 #675440 #874019 #a63122 #d6c7ae #e6d7bc"})
        foreach (int dpi in new int[] {96,120,144,192,240})
        {
            int opened=0, quit=0;
            using (var menu = new TrayMenu((s,e)=>opened++, (s,e)=>quit++))
            {
                var handle = menu.Handle;
                string name = style.Split('|')[0], colors = style.Split('|')[1];
                bool en = name == "cloud";
                Expect(menu.Appearance(en,colors), "valid theme");
                Expect(!menu.Appearance(!en,colors.Replace('#','?')), "invalid theme");
                Expect(menu.OpenAction.Text == (en ? "Open GCX" : "打开 GCX"), "language");
                menu.Measure(dpi);
                menu.PerformLayout();
                var open = menu.OpenAction.Bounds;
                var exit = menu.QuitAction.Bounds;
                var line = menu.Items[1].Bounds;
                Expect(open.Size == exit.Size && open.Height>=32*dpi/96, "two equal click targets");
                Expect(menu.Width<=134*dpi/96 && menu.Height<=82*dpi/96, "compact menu");
                Expect(open.Left == exit.Left && open.Left == menu.Width-open.Right &&
                       open.Top == menu.Height-exit.Bottom && open.Top > 0, "balanced insets");
                Expect(open.Bottom == line.Top && line.Bottom == exit.Top, "separator");
                foreach (var mode in new[]{"normal","open","exit"})
                {
                    if (mode=="open") menu.OpenAction.Select();
                    if (mode=="exit") menu.QuitAction.Select();
                    Expect(menu.OpenAction.Selected == (mode=="open") &&
                           menu.QuitAction.Selected == (mode=="exit"), "selection");
                    Draw(menu, args.Length==0 ? null :
                         Path.Combine(args[0],name+"-"+dpi+"-"+mode+".png"));
                }
                menu.OpenAction.PerformClick();
                menu.QuitAction.PerformClick();
                Expect(opened==1 && quit==1, "one dispatch per click");
            }
        }
        Console.WriteLine("PASS tray layout, selection, drawing and actions at five scales in five themes");
    }
}
