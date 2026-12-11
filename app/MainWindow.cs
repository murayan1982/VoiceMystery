using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

namespace VoiceMystery
{
    internal sealed class MainWindow : Window
    {
        private static readonly Brush BackgroundBrush = new SolidColorBrush(Color.FromRgb(20, 25, 34));
        private static readonly Brush PanelBrush = new SolidColorBrush(Color.FromRgb(36, 45, 60));
        private static readonly Brush TextBrush = new SolidColorBrush(Color.FromRgb(242, 238, 230));
        private static readonly Brush AccentBrush = new SolidColorBrush(Color.FromRgb(179, 212, 224));
        private static readonly Brush StatusBrush = new SolidColorBrush(Color.FromRgb(255, 213, 149));

        private readonly SessionClient client = new SessionClient();
        private readonly StackPanel content = new StackPanel { MaxWidth = 840 };
        private readonly WrapPanel actions = new WrapPanel { Margin = new Thickness(0, 22, 0, 0) };
        private readonly ScrollViewer scroll;
        private readonly TextBlock status;
        private PublicSession session;
        private Task activeOperation;
        private bool closing;
        private bool readyToClose;

        internal MainWindow()
        {
            Title = "Voice Mystery";
            Rect workArea = SystemParameters.WorkArea;
            Width = Math.Min(1280, workArea.Width);
            Height = Math.Min(800, workArea.Height);
            MinWidth = Math.Min(420, workArea.Width);
            MinHeight = Math.Min(320, workArea.Height);
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            Background = BackgroundBrush;
            Foreground = TextBrush;
            FontFamily = new FontFamily("Yu Gothic UI");
            UseLayoutRounding = true;

            var layout = new DockPanel();
            status = Label("", 16, StatusBrush);
            status.Margin = new Thickness(28, 8, 28, 16);
            status.Visibility = Visibility.Collapsed;
            AutomationProperties.SetAutomationId(status, "OperationStatus");
            DockPanel.SetDock(status, Dock.Bottom);
            layout.Children.Add(status);
            content.Margin = new Thickness(28, 36, 28, 28);
            scroll = new ScrollViewer
            {
                Content = content,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled
            };
            layout.Children.Add(scroll);
            Content = layout;
            Closing += OnClosing;
            ShowTitle();
        }

        private void ShowTitle()
        {
            ResetPage("Voice Mystery", "TitleHeading");
            AddAction("ニューゲーム", "NewGame", () => BeginOperation("事件を準備しています…", async () =>
            {
                session = await client.SendAsync("new_game", null);
                if (!closing)
                    ShowBriefing();
            }), true);
            AddAction("設定", "Settings", ShowSettings, false);
            AddAction("終了", "ExitGame", Close, false);
        }

        private void ShowSettings()
        {
            ResetPage("設定", "SettingsHeading");
            AddText("事件形式　固定事件（CASE 001）", "ScenarioSetting");
            AddText("対話形式　テキスト", "InputSetting");
            AddAction("タイトルに戻る", "SettingsBack", ShowTitle, true);
        }

        private void ShowBriefing()
        {
            ResetPage(session.Title, "BriefingHeading");
            AddText(session.Location, "ScenarioLocation");
            AddText(session.Overview, "ScenarioOverview");
            AddAction("調査開始", "StartInvestigation", () => BeginOperation("調査を開始しています…", async () =>
            {
                session = await client.SendAsync("start_investigation", session);
                if (!closing)
                    ShowInvestigation();
            }), true);
            AddReturnAction();
        }

        private void ShowInvestigation()
        {
            ResetPage(session.Title, "InvestigationHeading");
            AddText(session.Location, "ScenarioLocation");
            var evidence = Label("公開済みの証拠", 22, AccentBrush);
            evidence.Margin = new Thickness(0, 20, 0, 0);
            InsertContent(evidence);
            foreach (PublicClue clue in session.Clues)
            {
                var stack = new StackPanel();
                var title = Label(clue.Title, 20, AccentBrush);
                AutomationProperties.SetAutomationId(title, "ClueTitle");
                stack.Children.Add(title);
                var body = Label(clue.Evidence, 18, TextBrush);
                AutomationProperties.SetAutomationId(body, "ClueEvidence");
                body.Margin = new Thickness(0, 8, 0, 0);
                stack.Children.Add(body);
                InsertContent(new Border
                {
                    Background = PanelBrush, CornerRadius = new CornerRadius(5),
                    Padding = new Thickness(18), Margin = new Thickness(0, 10, 0, 0), Child = stack
                });
            }
            AddReturnAction();
        }

        private void AddReturnAction()
        {
            AddAction("タイトルに戻る", "ReturnToTitle", () => BeginOperation("事件を終了しています…", async () =>
            {
                await client.SendAsync("close_game", session);
                session = null;
                if (!closing)
                    ShowTitle();
            }), false);
        }

        private void ResetPage(string title, string automationId)
        {
            content.Children.Clear();
            actions.Children.Clear();
            var heading = Label(title, 42, AccentBrush);
            heading.FontWeight = FontWeights.SemiBold;
            AutomationProperties.SetAutomationId(heading, automationId);
            content.Children.Add(heading);
            content.Children.Add(actions);
            scroll.ScrollToHome();
            SetStatus("");
        }

        private void InsertContent(UIElement element)
        {
            content.Children.Insert(content.Children.Count - 1, element);
        }

        private void AddText(string text, string automationId)
        {
            var label = Label(text, 19, TextBrush);
            label.Margin = new Thickness(0, 12, 0, 0);
            AutomationProperties.SetAutomationId(label, automationId);
            InsertContent(label);
        }

        private static TextBlock Label(string text, double size, Brush color)
        {
            return new TextBlock { Text = text, FontSize = size, Foreground = color, TextWrapping = TextWrapping.Wrap };
        }

        private void AddAction(string label, string automationId, Action action, bool primary)
        {
            var button = new Button
            {
                Content = label, FontSize = 18, MinHeight = 44, Padding = new Thickness(20, 8, 20, 8),
                Margin = new Thickness(0, 0, 12, 10), Background = primary ? AccentBrush : PanelBrush,
                Foreground = primary ? BackgroundBrush : TextBrush, BorderBrush = AccentBrush
            };
            AutomationProperties.SetAutomationId(button, automationId);
            button.Click += (sender, args) => action();
            actions.Children.Add(button);
        }

        private void SetStatus(string text)
        {
            status.Text = text;
            status.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        }

        private async void BeginOperation(string message, Func<Task> operation)
        {
            if (closing || activeOperation != null)
                return;
            actions.IsEnabled = false;
            SetStatus(message);
            activeOperation = PerformOperationAsync(operation);
            try { await activeOperation; }
            finally
            {
                activeOperation = null;
                if (!closing)
                    actions.IsEnabled = true;
            }
        }

        private async Task PerformOperationAsync(Func<Task> operation)
        {
            // Let WPF render the preparation state before starting the process.
            await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.Background);
            if (closing)
                return;
            try { await operation(); }
            catch (SessionRejectedException error)
            {
                if (!closing)
                    SetStatus(error.Code == "scenario_invalid" ? "事件を開始できませんでした。もう一度お試しください。"
                        : "操作を完了できませんでした。もう一度お試しください。");
            }
            catch (Exception)
            {
                session = null;
                if (!closing)
                {
                    ShowTitle();
                    SetStatus("ゲームとの接続が切れました。ニューゲームからもう一度お試しください。");
                }
            }
        }

        private async void OnClosing(object sender, CancelEventArgs args)
        {
            if (readyToClose)
                return;
            args.Cancel = true;
            if (closing)
                return;

            closing = true;
            actions.IsEnabled = false;
            SetStatus("終了しています…");
            Stopwatch timer = Stopwatch.StartNew();
            await Task.Yield();
            try
            {
                Task pending = activeOperation;
                int remaining = Math.Max(0, 2000 - (int)timer.ElapsedMilliseconds);
                if (pending != null)
                    await Task.WhenAny(pending, Task.Delay(remaining));
                remaining = Math.Max(0, 2000 - (int)timer.ElapsedMilliseconds);
                if (pending == null || pending.IsCompleted)
                    await client.ShutdownAsync(remaining);
                else
                    await client.AbortAsync();
            }
            finally
            {
                readyToClose = true;
                Close();
            }
        }
    }
}
