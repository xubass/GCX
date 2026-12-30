// Save a byte-for-byte copy of a preview supplied by the controller.
// Only the Windows dialog can select a destination.
using System;
using System.Collections.Generic;
using System.IO;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal sealed class ImageDownload
{
    readonly byte[] bytes;
    readonly bool chinese;
    readonly string extension;
    internal readonly string FileName;

    internal ImageDownload(string message)
    {
        int separator = message.IndexOf('\t');
        if (separator < 0) throw new InvalidDataException();
        var meta = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(
            message.Substring(0,separator));
        chinese = (bool)meta["chinese"];
        string name = Path.GetFileName((string)meta["name"]);
        int comma = message.IndexOf(',',separator+1);
        if (comma < 0) throw new InvalidDataException();
        switch (message.Substring(separator+1,comma-separator-1))
        {
            case "data:image/png;base64": extension = ".png"; break;
            case "data:image/jpeg;base64":
                extension = Path.GetExtension(name).ToLowerInvariant()==".jpeg" ? ".jpeg" : ".jpg";
                break;
            case "data:image/webp;base64": extension = ".webp"; break;
            case "data:image/gif;base64": extension = ".gif"; break;
            default: throw new InvalidDataException();
        }
        FileName = Path.ChangeExtension(name,extension);
        bytes = Convert.FromBase64String(message.Substring(comma+1));
        if (bytes.Length==0 || bytes.Length>16*1024*1024) throw new InvalidDataException();
    }

    internal string Save(Func<SaveFileDialog,DialogResult> choose)
    {
        using (var dialog = new SaveFileDialog())
        {
            dialog.Title = chinese ? "下载原图" : "Download original image";
            dialog.FileName = FileName;
            dialog.DefaultExt = extension.Substring(1);
            dialog.AddExtension = true;
            dialog.Filter = extension.Substring(1).ToUpperInvariant()+" (*"+extension+")|*"+extension;
            dialog.OverwritePrompt = true;
            dialog.CheckPathExists = true;
            dialog.RestoreDirectory = true;
            string downloads = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),"Downloads");
            if (Directory.Exists(downloads)) dialog.InitialDirectory = downloads;
            if (choose(dialog)!=DialogResult.OK) return "cancelled";
            return WriteCopy(dialog.FileName);
        }
    }

    string WriteCopy(string destination)
    {
        string ext = Path.GetExtension(destination).ToLowerInvariant();
        if (ext!=extension && !(IsJpeg(ext) && IsJpeg(extension))) return "extension";
        // Fully write the new copy before replacing a user-approved destination.
        bool replace = File.Exists(destination);
        string temp = Path.Combine(Path.GetDirectoryName(destination),Path.GetRandomFileName());
        var file = new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None);
        try
        {
            using (file) { file.Write(bytes,0,bytes.Length); file.Flush(true); }
            if (replace) File.Replace(temp,destination,null);
            else File.Move(temp,destination);
            return "saved";
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }

    static bool IsJpeg(string ext) { return ext==".jpg" || ext==".jpeg"; }
}
