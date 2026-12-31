using System;
using System.IO;
using System.IO.Compression;
using System.Diagnostics;
using System.Reflection;
using System.Windows.Forms;
using Microsoft.Win32;

class Setup {
    const string Product = "NODAL Workspace Alpha";
    const string RegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\NODALWorkspaceAlpha";
    [STAThread]
    static int Main(string[] args) {
        bool test = args.Length == 2 && args[0] == "--test";
        try {
            if (!Environment.Is64BitOperatingSystem) throw new Exception("Windows x64 required.");
            string root = test ? Path.GetFullPath(args[1]) : Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NODAL", "WorkspaceAlpha");
            string exe = Path.Combine(root, "NODAL Workspace.exe");
            if (Directory.Exists(root) || (!test && Registry.CurrentUser.OpenSubKey(RegistryPath) != null))
                throw new Exception("Alpha already installed. Uninstall it first. Your local data will be retained.");
            if (!test && MessageBox.Show("Install NODAL Workspace 0.1.0-alpha for this Windows user?\n\n" +
                "The existing NODAL installation is separate. Voice assets are optional.", Product,
                MessageBoxButtons.OKCancel) != DialogResult.OK) return 2;
            string stage = Path.Combine(Path.GetDirectoryName(root), ".nw-" + Guid.NewGuid().ToString("N").Substring(0, 10));
            if (Directory.Exists(stage)) throw new IOException("Staging directory already exists.");
            if (!test && File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Product + ".lnk")))
                throw new IOException("Start menu shortcut already exists.");
            Directory.CreateDirectory(stage);
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Payload"))
            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
            using (var list = File.CreateText(Path.Combine(stage, "installed-files.txt"))) {
                foreach (var entry in zip.Entries) {
                    if (root.Length + entry.FullName.Length + 1 >= 260)
                        throw new IOException("Installation path exceeds the Windows path limit.");
                    string path = Path.GetFullPath(Path.Combine(stage, entry.FullName));
                    if (!path.StartsWith(stage + "\\", StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Invalid payload path");
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    entry.ExtractToFile(path);
                    list.WriteLine(entry.FullName);
                }
            }
            File.WriteAllText(Path.Combine(stage, "alpha.install"), test ? "test" : "user");
            Directory.Move(stage, root);
            if (!test) {
                string link = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Product + ".lnk");
                if (File.Exists(link)) throw new Exception("Start menu shortcut already exists.");
                dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                dynamic shortcut = shell.CreateShortcut(link);
                shortcut.TargetPath = exe;
                shortcut.WorkingDirectory = root;
                shortcut.Save();
                using (var k = Registry.CurrentUser.CreateSubKey(RegistryPath)) {
                    k.SetValue("DisplayName", Product);
                    k.SetValue("DisplayVersion", "0.1.0-alpha");
                    k.SetValue("Publisher", "NODAL");
                    k.SetValue("InstallLocation", root);
                    k.SetValue("DisplayIcon", exe);
                    k.SetValue("UninstallString", "\"" + exe + "\" --uninstall");
                    k.SetValue("NoModify", 1);
                    k.SetValue("NoRepair", 1);
                }
                Process.Start(exe);
            }
            return 0;
        } catch (Exception ex) {
            if (!test) MessageBox.Show(ex.Message, Product);
            else File.WriteAllText(args[1] + ".error", ex.ToString());
            return 1;
        }
    }
}
