// Exercise the production Windows dialog options and save code, without
// showing a picker or interacting with a real Downloads directory.
using System;
using System.IO;
using System.Text;
using System.Windows.Forms;

static class ImageDownloadChecks
{
    [STAThread]
    static void Main(string[] args)
    {
        string line = File.ReadAllText(args[0], Encoding.UTF8);
        if (!line.StartsWith("!saveImage ")) throw new Exception("Missing native command");
        var download = new ImageDownload(line.Substring("!saveImage ".Length));
        string path = args[1];
        if (download.Save(dialog => {
            if (!dialog.OverwritePrompt || !dialog.AddExtension || dialog.FileName!="kitten.png"
                    || dialog.DefaultExt!="png" || dialog.Title!="下载原图")
                throw new Exception("Invalid file dialog options");
            dialog.FileName=path;
            return DialogResult.Cancel;
        })!="cancelled" || File.Exists(path)) throw new Exception("Cancelled download wrote a file");
        if (download.Save(dialog => {
            dialog.FileName=path+".exe";
            return DialogResult.OK;
        })!="extension" || File.Exists(path+".exe")) throw new Exception("Unexpected extension");
        Func<SaveFileDialog, DialogResult> choose=dialog => {
            dialog.FileName=path;
            return DialogResult.OK;
        };
        if (download.Save(choose)!="saved" || !File.Exists(path)) throw new Exception("Save failed");
        if (download.Save(choose)!="saved") throw new Exception("Replace failed");
    }
}
