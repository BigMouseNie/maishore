using System;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

static class Client
{
    static readonly Assembly Exe = Assembly.GetExecutingAssembly();
    static readonly string Home = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MaiShore");
    const string Origin = "http://127.0.0.1:19351/";

    static byte[] Resource(string name)
    {
        using (Stream stream = Exe.GetManifestResourceStream(name))
        using (var buffer = new MemoryStream())
        {
            stream.CopyTo(buffer);
            return buffer.ToArray();
        }
    }

    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern bool SetProcessDpiAwarenessContext(IntPtr mode);

    [STAThread]
    static void Main()
    {
        try
        {
            SetProcessDpiAwarenessContext(new IntPtr(-4));
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            AppDomain.CurrentDomain.AssemblyResolve += (sender, args) => {
                string name = new AssemblyName(args.Name).Name;
                if (name != "Microsoft.Web.WebView2.Core" && name != "Microsoft.Web.WebView2.WinForms")
                    return null;
                return Assembly.Load(Resource(name + ".dll"));
            };
            Run();
        }
        catch (Exception e) { Error(e); }
    }

    static void Error(Exception e)
    {
        MessageBox.Show("无法打开客户端，请检查 Microsoft Edge WebView2 运行时。\n" + e.Message, "MaiShore");
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void Run()
    {
        string sdk = Path.Combine(Home, "1.0.2903.40");
        Directory.CreateDirectory(sdk);
        foreach (string file in new [] {"WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt"})
        {
            string path = Path.Combine(sdk, file);
            byte[] bytes = Resource(file);
            if (!File.Exists(path) || !System.Linq.Enumerable.SequenceEqual(File.ReadAllBytes(path), bytes))
                File.WriteAllBytes(path, bytes);
        }
        CoreWebView2Environment.SetLoaderDllFolderPath(sdk);
        var form = new Form {
            Text = "MaiShore  ·  大肥鱼", Icon = new Icon(new MemoryStream(Resource("app.ico")), 48, 48),
            AutoScaleMode = AutoScaleMode.Dpi, AutoScaleDimensions = new SizeF(96,96),
            Width = 900, Height = 780, MinimumSize = new Size(540,520),
            StartPosition = FormStartPosition.CenterScreen
        };
        var view = new WebView2 { Dock = DockStyle.Fill };
        form.Controls.Add(view);
        form.Shown += async (sender, args) => {
            try
            {
                var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Home, "Profile"));
                await view.EnsureCoreWebView2Async(env);
                var core = view.CoreWebView2;
                core.Settings.AreDevToolsEnabled = false;
                core.Settings.AreDefaultContextMenusEnabled = false;
                core.Settings.IsPasswordAutosaveEnabled = false;
                core.Settings.IsWebMessageEnabled = false;
                core.NewWindowRequested += (s,e) => e.Handled = true;
                core.NavigationStarting += (s,e) => e.Cancel = e.Uri != Origin;
                core.AddWebResourceRequestedFilter(Origin, CoreWebView2WebResourceContext.Document);
                core.WebResourceRequested += (s,e) => {
                    if (e.Request.Uri == Origin)
                        e.Response = env.CreateWebResourceResponse(
                            new MemoryStream(Resource("room.html")), 200, "OK",
                            "Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n" +
                            "Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' blob:; form-action 'none'; base-uri 'none'");
                };
                core.Navigate(Origin);
            }
            catch (Exception e) { Error(e); form.Close(); }
        };
        Application.Run(form);
    }
}
