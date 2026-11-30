// H3-Panel.exe: загрузчик панели h3-dashboard. Работает в трее без окна консоли.
// Иконка анимированная (4 кадра пульса, смена раз в секунду), кадры зашиты ресурсами.
// Вывод сервера, коды выхода и события пишутся в logs\panel.log.
// Меню иконки: Открыть дашборд, Открыть лог, Перезапустить сервер, Выход.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

class H3Panel
{
    static readonly object LogLock = new object();
    static readonly UTF8Encoding Utf8Bom = new UTF8Encoding(true);
    static string logPath;
    static volatile bool stopping;
    static volatile Process current;

    static void Log(string line)
    {
        try
        {
            lock (LogLock) { File.AppendAllText(logPath, line + Environment.NewLine, Utf8Bom); }
        }
        catch { }
    }

    static void ServerLoop()
    {
        string root = @"E:\TEXT_MODELS\VideoMadels";
        string dashDir = Path.Combine(root, "dashboard");
        string python = @"C:\Users\user\AppData\Local\Programs\Python\Python311\python.exe";
        string vkIcd = @"C:\Windows\System32\DriverStore\FileRepository\nvgridsw.inf_amd64_bb319b176a38f4be\n-vk64.json";
        while (!stopping)
        {
            Log("=== H3-Panel.exe: запуск сервера " + DateTime.Now);
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = python;
            psi.Arguments = "server.py --port 8790 --root \"" + root + "\"";
            psi.WorkingDirectory = dashDir;
            psi.UseShellExecute = false;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.CreateNoWindow = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            psi.StandardErrorEncoding = new UTF8Encoding(false);
            psi.EnvironmentVariables["VK_ICD_FILENAMES"] = vkIcd;
            psi.EnvironmentVariables["VK_DRIVER_FILES"] = vkIcd;
            psi.EnvironmentVariables["H3_WEIGHT_TMPDIR"] = Path.Combine(root, "tmp");
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            int exit = -1;
            try
            {
                Process p = Process.Start(psi);
                current = p;
                p.OutputDataReceived += (s, e) => { if (e.Data != null) Log("[out] " + e.Data); };
                p.ErrorDataReceived += (s, e) => { if (e.Data != null) Log("[err] " + e.Data); };
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                p.WaitForExit();
                exit = p.ExitCode;
            }
            catch (Exception ex)
            {
                Log("[err] не удалось запустить сервер: " + ex.Message);
            }
            current = null;
            if (stopping) break;
            Log("=== сервер завершился, код=" + exit + " " + DateTime.Now + ". Перезапуск через 5 с.");
            for (int i = 0; i < 50 && !stopping; i++) Thread.Sleep(100);
        }
        Log("=== H3-Panel.exe: остановка по команде " + DateTime.Now);
    }

    [STAThread]
    static void Main()
    {
        string root = @"E:\TEXT_MODELS\VideoMadels";
        Directory.CreateDirectory(Path.Combine(root, "logs"));
        Directory.CreateDirectory(Path.Combine(root, "tmp"));
        logPath = Path.Combine(root, @"logs\panel.log");

        // Кадры иконки: встроены ресурсами (h3frame0..3.ico), грузим по именам.
        Icon[] frames = new Icon[4];
        Assembly asm = Assembly.GetExecutingAssembly();
        for (int i = 0; i < 4; i++)
        {
            Stream st = asm.GetManifestResourceStream("h3frame" + i + ".ico");
            if (st != null) { frames[i] = new Icon(st); st.Close(); }
        }

        Thread worker = new Thread(ServerLoop);
        worker.IsBackground = true;
        worker.Start();

        NotifyIcon tray = new NotifyIcon();
        tray.Icon = frames[0] != null ? frames[0] : SystemIcons.Application;
        tray.Visible = true;
        tray.Text = "H3-Panel: сервер генерации на :8790";

        ContextMenuStrip menu = new ContextMenuStrip();
        ToolStripMenuItem miDash = new ToolStripMenuItem("Открыть дашборд");
        miDash.Click += (s, e) =>
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = "http://127.0.0.1:8790/";
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch (Exception ex) { Log("[err] не удалось открыть браузер: " + ex.Message); }
        };
        ToolStripMenuItem miLog = new ToolStripMenuItem("Открыть лог");
        miLog.Click += (s, e) => { try { Process.Start("notepad.exe", logPath); } catch { } };
        ToolStripMenuItem miRestart = new ToolStripMenuItem("Перезапустить сервер");
        miRestart.Click += (s, e) =>
        {
            Log("=== перезапуск сервера по команде из трея " + DateTime.Now);
            Process p = current;
            if (p != null) { try { p.Kill(); } catch { } }
        };
        ToolStripMenuItem miExit = new ToolStripMenuItem("Выход (остановить сервер)");
        miExit.Click += (s, e) =>
        {
            stopping = true;
            Process p = current;
            if (p != null) { try { p.Kill(); } catch { } }
            tray.Visible = false;
            Application.Exit();
        };
        menu.Items.Add(miDash);
        menu.Items.Add(miLog);
        menu.Items.Add(miRestart);
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(miExit);
        tray.ContextMenuStrip = menu;
        tray.DoubleClick += (s, e) => miDash.PerformClick();

        // Медленная анимация: смена кадра раз в секунду.
        int[] frameIdx = { 0 };
        System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
        timer.Interval = 1000;
        timer.Tick += (s, e) =>
        {
            frameIdx[0] = (frameIdx[0] + 1) % 4;
            if (frames[frameIdx[0]] != null) tray.Icon = frames[frameIdx[0]];
        };
        timer.Start();

        Application.Run();
        timer.Stop();
        tray.Visible = false;
        tray.Dispose();
    }
}
