using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

class Launcher {
    const string Product = "NODAL Workspace Alpha";
    const string RegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\NODALWorkspaceAlpha";
    static readonly string Local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NODAL");

    static void Remove(string root, bool test) {
        string marker = Path.Combine(root, "alpha.install");
        if (File.ReadAllText(marker) != (test ? "test" : "user") ||
            (!test && root != Path.Combine(Local, "WorkspaceAlpha"))) throw new IOException("Invalid installation");
        string list = Path.Combine(root, "installed-files.txt");
        foreach (string file in File.ReadAllLines(list)) {
            string path = Path.GetFullPath(Path.Combine(root, file));
            if (!path.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase))
                throw new IOException("Invalid manifest");
            File.Delete(path);
        }
        if (!test) {
            File.Delete(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Product + ".lnk"));
            Registry.CurrentUser.DeleteSubKey(RegistryPath, false);
        }
        File.Delete(list);
        File.Delete(marker);
        foreach (var dir in Directory.GetDirectories(root, "*", SearchOption.AllDirectories).OrderByDescending(d => d.Length))
            if (Directory.GetFileSystemEntries(dir).Length == 0) Directory.Delete(dir);
        if (Directory.GetFileSystemEntries(root).Length == 0) Directory.Delete(root);
    }

    [STAThread]
    static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        try {
            if (args.Length == 4 && args[0] == "--cleanup") {
                if (args[3] == "test" && !Path.GetFileName(args[2]).StartsWith("AlphaTest-", StringComparison.Ordinal))
                    throw new IOException("Invalid test location.");
                try { if (!Process.GetProcessById(int.Parse(args[1])).WaitForExit(10000)) return 1; }
                catch (ArgumentException) { }
                Remove(args[2], args[3] == "test");
                return 0;
            }
            bool test = File.ReadAllText(Path.Combine(root, "alpha.install")) == "test";
            string data = test ? root + "-data" : Path.Combine(Local, "WorkspaceAlphaData");
            bool created;
            using (var mutex = new Mutex(true, @"Local\NODAL-WorkspaceAlpha-" + (test ? root.GetHashCode().ToString() : Local.GetHashCode().ToString()), out created)) {
                if (!created) throw new IOException("Close the running Alpha first.");
                if (args.Length == 1 && args[0] == "--uninstall") {
                    if (!test && MessageBox.Show("Remove NODAL Workspace Alpha? Settings, identities, models and work are kept.",
                        Product, MessageBoxButtons.YesNo) != DialogResult.Yes) return 2;
                    string copy = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N") + ".exe");
                    File.Copy(Application.ExecutablePath, copy);
                    Process.Start(copy, "--cleanup " + Process.GetCurrentProcess().Id + " \"" + root + "\" " + (test ? "test" : "user"));
                    return 0;
                }
                string rt = Path.Combine(root, "runtime");
                var start = new ProcessStartInfo(Path.Combine(rt, "pythonw.exe"));
                start.Arguments = "-I -B \"" + Path.Combine(root, "app", "launch.py") + "\"" +
                    (test && args.Length == 1 && args[0] == "--smoke" ? " --smoke" : "");
                start.WorkingDirectory = root;
                start.UseShellExecute = false;
                start.CreateNoWindow = true;
                start.EnvironmentVariables["NODAL_DATA_ROOT"] = data;
                start.EnvironmentVariables["TCL_LIBRARY"] = Path.Combine(rt, "tcl", "tcl8.6");
                start.EnvironmentVariables["TK_LIBRARY"] = Path.Combine(rt, "tcl", "tk8.6");
                using (var process = Process.Start(start)) {
                    process.WaitForExit();
                    return process.ExitCode;
                }
            }
        } catch (Exception ex) {
            if (File.Exists(Path.Combine(root, "alpha.install")) && File.ReadAllText(Path.Combine(root, "alpha.install")) == "test")
                File.WriteAllText(root + ".error", ex.ToString());
            else MessageBox.Show(ex.Message, Product);
            return 1;
        }
    }
}
