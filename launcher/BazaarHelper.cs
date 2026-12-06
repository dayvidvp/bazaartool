// Bazaar Helper launcher: replaces start.bat / start_overlay.vbs with a real
// .exe that has its own icon and can be pinned to the taskbar or Start.
//
//   "Bazaar Helper.exe"         start the overlay (no console window)
//   "Bazaar Helper.exe" --web   start the browser version (start_web.bat)
//   "Bazaar Helper.exe" <args>  other args are passed to backend.overlay
//                               (e.g. --no-mono)
//
// It also keeps a Start Menu shortcut up to date that carries the same
// AppUserModelID as the overlay window, so the pinned icon and the running
// window share one taskbar button.
//
// Build: launcher\build_launcher.bat

using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("Bazaar Helper")]
[assembly: System.Reflection.AssemblyProduct("Bazaar Helper")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]

static class Launcher
{
    public const string AppId = "BazaarTool.BazaarHelper";
    const string AppName = "Bazaar Helper";

    [STAThread]
    static int Main(string[] args)
    {
        string exePath = System.Reflection.Assembly.GetExecutingAssembly().Location;
        string root = Path.GetDirectoryName(exePath);

        try { StartMenuShortcut.Ensure(exePath, root); }
        catch { /* never block starting the app on the shortcut */ }

        try
        {
            if (args.Any(a => a.Equals("--web", StringComparison.OrdinalIgnoreCase)))
                return RunBat(root, "start_web.bat", hidden: false);

            string pythonw = Path.Combine(root, @".venv\Scripts\pythonw.exe");
            if (!File.Exists(pythonw))
            {
                // First run: start.bat creates the venv and installs requirements.
                return RunBat(root, "start.bat", hidden: false);
            }

            var psi = new ProcessStartInfo
            {
                FileName = pythonw,
                Arguments = "-m backend.overlay" + JoinArgs(args),
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            Process.Start(psi);
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show("Bazaar Helper kon niet starten:\n\n" + ex.Message, AppName,
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    static int RunBat(string root, string name, bool hidden)
    {
        string bat = Path.Combine(root, name);
        if (!File.Exists(bat))
        {
            MessageBox.Show(name + " niet gevonden in:\n" + root, AppName,
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        var psi = new ProcessStartInfo
        {
            FileName = bat,
            WorkingDirectory = root,
            UseShellExecute = true,
            WindowStyle = hidden ? ProcessWindowStyle.Hidden : ProcessWindowStyle.Normal,
        };
        Process.Start(psi);
        return 0;
    }

    static string JoinArgs(string[] args)
    {
        var sb = new StringBuilder();
        foreach (var a in args)
        {
            sb.Append(' ');
            if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) sb.Append(a);
            else sb.Append('"').Append(a.Replace("\"", "\\\"")).Append('"');
        }
        return sb.ToString();
    }
}

static class StartMenuShortcut
{
    // Creates/updates "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Bazaar Helper.lnk".
    public static void Ensure(string exePath, string root)
    {
        string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
        string lnkPath = Path.Combine(programs, "Bazaar Helper.lnk");

        var link = (IShellLinkW)new CShellLink();
        if (File.Exists(lnkPath))
        {
            ((IPersistFile)link).Load(lnkPath, 0);
            var sb = new StringBuilder(1024);
            link.GetPath(sb, sb.Capacity, IntPtr.Zero, 0);
            if (string.Equals(sb.ToString(), exePath, StringComparison.OrdinalIgnoreCase))
                return; // already correct
        }

        link = (IShellLinkW)new CShellLink();
        link.SetPath(exePath);
        link.SetWorkingDirectory(root);
        link.SetDescription("Bazaar Helper overlay");
        link.SetIconLocation(exePath, 0);

        var store = (IPropertyStore)link;
        var key = new PropertyKey(new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5); // System.AppUserModel.ID
        var pv = PropVariant.FromString(Launcher.AppId);
        try
        {
            store.SetValue(ref key, ref pv);
            store.Commit();
        }
        finally { pv.Clear(); }

        ((IPersistFile)link).Save(lnkPath, true);
    }

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class CShellLink { }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLinkW
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cch, IntPtr pfd, uint fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cch);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cch);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cch);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out short pwHotkey);
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cch, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
        void Resolve(IntPtr hwnd, uint fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
    interface IPropertyStore
    {
        void GetCount(out uint cProps);
        void GetAt(uint iProp, out PropertyKey pkey);
        void GetValue(ref PropertyKey key, out PropVariant pv);
        void SetValue(ref PropertyKey key, ref PropVariant pv);
        void Commit();
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    struct PropertyKey
    {
        public Guid fmtid;
        public uint pid;
        public PropertyKey(Guid f, uint p) { fmtid = f; pid = p; }
    }

    [StructLayout(LayoutKind.Explicit)]
    struct PropVariant
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr p;
        [FieldOffset(16)] public IntPtr p2; // pad to full PROPVARIANT size on x64

        public static PropVariant FromString(string s)
        {
            var v = new PropVariant();
            v.vt = 31; // VT_LPWSTR
            v.p = Marshal.StringToCoTaskMemUni(s);
            return v;
        }

        public void Clear()
        {
            if (p != IntPtr.Zero) { Marshal.FreeCoTaskMem(p); p = IntPtr.Zero; }
            vt = 0;
        }
    }
}
