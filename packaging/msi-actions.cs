// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Deferred MSI actions run as the installing user. No elevated service/account is used.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

public static class CosMsiActions
{
    private const string CredentialService = "ChiefOfStaff";
    private const string PublisherKey = "updates.signing.private-key";
    private const uint GenericCredential = 1;
    private const int ErrorNotFound = 1168;

    // Win32 CREDENTIALW. Only the type, target and username identify ownership.
    // Keep credential blobs as opaque pointers and never copy them into managed memory.
    [StructLayout(LayoutKind.Sequential)]
    private struct Credential
    {
        public uint Flags, Type;
        public IntPtr TargetName, Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
        public uint CredentialBlobSize;
        public IntPtr CredentialBlob;
        public uint Persist, AttributeCount;
        public IntPtr Attributes, TargetAlias, UserName;
    }

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool CredEnumerateW(string filter, uint flags, out uint count,
                                               out IntPtr credentials);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool CredDeleteW(string target, uint type, uint flags);
    [DllImport("advapi32.dll")]
    private static extern void CredFree(IntPtr credentials);

    private static void ClearAppCredentials()
    {
        uint count;
        IntPtr entries;
        if (!CredEnumerateW(null, 0, out count, out entries))
        {
            int error = Marshal.GetLastWin32Error();
            if (error == ErrorNotFound) return;
            throw new Win32Exception(error);
        }
        try
        {
            for (int i = 0; i < count; ++i)
            {
                IntPtr entry = Marshal.ReadIntPtr(entries, i * IntPtr.Size);
                var credential = (Credential)Marshal.PtrToStructure(entry, typeof(Credential));
                if (credential.Type != GenericCredential) continue;
                string target = Marshal.PtrToStringUni(credential.TargetName);
                string user = Marshal.PtrToStringUni(credential.UserName);
                if (String.IsNullOrEmpty(user) ||
                    String.Equals(user, PublisherKey, StringComparison.OrdinalIgnoreCase)) continue;
                // python-keyring stores its current username at the bare service name
                // and displaced usernames under username@service.
                if (!String.Equals(target, CredentialService, StringComparison.OrdinalIgnoreCase) &&
                    !String.Equals(target, user + "@" + CredentialService, StringComparison.OrdinalIgnoreCase)) continue;
                if (!CredDeleteW(target, GenericCredential, 0))
                {
                    int error = Marshal.GetLastWin32Error();
                    if (error != ErrorNotFound) throw new Win32Exception(error);
                }
            }
        }
        finally { CredFree(entries); }
    }

    // Windows CreateProcess/CLR argument quoting, including trailing backslashes.
    public static string QuoteArgument(string value)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in value)
        {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') { result.Append('\\', slashes * 2 + 1); result.Append(c); }
            else { result.Append('\\', slashes); result.Append(c); }
            slashes = 0;
        }
        result.Append('\\', slashes * 2);
        return result.Append('"').ToString();
    }

    public static string PowerShellArguments(string script, string root, string stage, string transaction)
    {
        string[] arguments;
        if (stage == "remove-legacy" || stage == "clean-programs" || stage == "clear-data" || stage == "snapshot" || stage == "configure" || stage == "prepare" || stage == "uninstall" ||
            stage == "rollback" || stage == "commit")
        {
            arguments = new[] { "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", script, "-InstallDir", root, "-Stage", stage,
                "-Transaction", transaction };
        }
        else { throw new ArgumentException("Unknown MSI lifecycle stage"); }
        for (int i = 0; i < arguments.Length; i++) arguments[i] = QuoteArgument(arguments[i]);
        return string.Join(" ", arguments);
    }

    private static void AppendLog(string log, string text)
    {
        try { if (log != null) File.AppendAllText(log, text); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    public static int Main(string[] args)
    {
        string temporary = null;
        string log = null;
        try
        {
            if (args.Length == 2 && args[0] == "report-failure")
            {
                Uri releases;
                if (!Uri.TryCreate(args[1], UriKind.Absolute, out releases) || releases.Scheme != Uri.UriSchemeHttps)
                    throw new ArgumentException("Expected an HTTPS release page");
                string message = "Windows Installer could not finish installing Chief of Staff. " +
                    "Close any open Chief of Staff windows, then download and run the latest MSI. " +
                    "Leave the option to clear existing app data unchecked to keep your settings.\n\n" +
                    releases + "\n\nOpen the release page now?";
                if (MessageBox.Show(message, "Chief of Staff setup failed", MessageBoxButtons.YesNo,
                    MessageBoxIcon.Error) == DialogResult.Yes)
                    Process.Start(new ProcessStartInfo(releases.AbsoluteUri) { UseShellExecute = true });
                return 0;
            }
            if (args.Length != 3) throw new ArgumentException("Expected stage, directory and transaction");
            string stage = args[0];
            string root = Path.GetFullPath(args[1]);
            int level;
            if (Int32.TryParse(Environment.GetEnvironmentVariable("COS_VERBOSE"), out level) && level >= 2)
            {
                try {
                    string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                    string logs = Path.Combine(local,
                                               "ChiefOfStaff", "logs");
                    Directory.CreateDirectory(logs);
                    log = Path.Combine(logs, "install-msi-" + Guid.NewGuid().ToString("N") + ".log");
                    AppendLog(log, stage + " " + root + Environment.NewLine);
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            temporary = Path.Combine(Path.GetTempPath(), "priority-msi-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(temporary);
            foreach (string name in new[] { "lifecycle.ps1", "msi-lifecycle.ps1" })
            {
                string resourceName = name == "lifecycle.ps1" ? "CosLifecycle" : "CosMsiLifecycle";
                using (var resource = Assembly.GetExecutingAssembly().GetManifestResourceStream(resourceName))
                using (var output = File.Create(Path.Combine(temporary, name)))
                {
                    if (resource == null) throw new InvalidOperationException("Missing lifecycle resource");
                    resource.CopyTo(output);
                }
            }
            string powershell = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System),
                                            "WindowsPowerShell", "v1.0", "powershell.exe");
            string script = Path.Combine(temporary, "msi-lifecycle.ps1");
            var start = new ProcessStartInfo(powershell, PowerShellArguments(script, root, stage, args[2]));
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.WindowStyle = ProcessWindowStyle.Hidden;
            start.RedirectStandardOutput = true;
            start.RedirectStandardError = true;
            using (var process = Process.Start(start))
            {
                var stdout = process.StandardOutput.ReadToEndAsync();
                var stderr = process.StandardError.ReadToEndAsync();
                if (!process.WaitForExit(30 * 60 * 1000))
                {
                    process.Kill();
                    throw new TimeoutException("MSI lifecycle action timed out");
                }
                AppendLog(log, stdout.Result + stderr.Result);
                // Run only after the lifecycle script validates the profile and
                // finishes the file reset, including when the profile was absent.
                if (process.ExitCode == 0 && stage == "clear-data") ClearAppCredentials();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            try { if (log != null) File.AppendAllText(log, error.ToString()); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            return 1;
        }
        finally
        {
            if (temporary != null)
            {
                try {
                    File.Delete(Path.Combine(temporary, "lifecycle.ps1"));
                    File.Delete(Path.Combine(temporary, "msi-lifecycle.ps1"));
                    Directory.Delete(temporary);
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }
}
