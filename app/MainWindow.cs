using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;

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
        private TextBox questionDraft;
        private Button sendQuestion;
        private TextBlock draftNotice;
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
            InsertContent(InvestigationColumns(ScenePanel(), EvidencePanel()));
            var latestReply = Label("", 19, TextBrush);
            latestReply.Visibility = Visibility.Collapsed;
            latestReply.Margin = new Thickness(0, 20, 0, 0);
            AutomationProperties.SetAutomationId(latestReply, "LatestReply");
            InsertContent(latestReply);
            InsertContent(DraftPanel(latestReply));
            AddReturnAction();
        }

        private Grid InvestigationColumns(FrameworkElement scene, FrameworkElement evidence)
        {
            var grid = new Grid { Margin = new Thickness(0, 18, 0, 0) };
            grid.ColumnDefinitions.Add(new ColumnDefinition());
            grid.ColumnDefinitions.Add(new ColumnDefinition());
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            grid.Children.Add(scene);
            grid.Children.Add(evidence);

            bool? stacked = null;
            Action arrange = () =>
            {
                bool narrow = scroll.ActualWidth < 740;
                if (stacked == narrow)
                    return;
                stacked = narrow;
                grid.ColumnDefinitions[1].Width = narrow ? new GridLength(0) : new GridLength(1, GridUnitType.Star);
                Grid.SetColumn(evidence, narrow ? 0 : 1);
                Grid.SetRow(evidence, narrow ? 1 : 0);
                evidence.Margin = narrow ? new Thickness(0, 20, 0, 0) : new Thickness(22, 0, 0, 0);
            };
            grid.SizeChanged += (sender, args) => arrange();
            arrange();
            return grid;
        }

        private StackPanel ScenePanel()
        {
            var panel = new StackPanel();
            var location = Label(session.Location, 22, AccentBrush);
            AutomationProperties.SetAutomationId(location, "ScenarioLocation");
            panel.Children.Add(location);

            var stage = new Grid
            {
                Height = 244, Margin = new Thickness(0, 10, 0, 10),
                Background = PanelBrush, ClipToBounds = true
            };
            string background = session.BackgroundAssetId == "bg_manor_study"
                ? Path.Combine("assets", "backgrounds", "manor_study.png") : null;
            string portrait = session.Character.PortraitAssetId == "portrait_elena_normal"
                ? Path.Combine("assets", "characters", "elena", "normal.png") : null;
            stage.Children.Add(BackgroundVisual(background, session.Location));
            stage.Children.Add(PortraitVisual(portrait, session.Character.Name));
            panel.Children.Add(stage);

            var name = Label(session.Character.Name, 22, TextBrush);
            AutomationProperties.SetAutomationId(name, "CharacterName");
            panel.Children.Add(name);
            var role = Label(session.Character.Role, 17, AccentBrush);
            AutomationProperties.SetAutomationId(role, "CharacterRole");
            panel.Children.Add(role);
            return panel;
        }

        private static FrameworkElement BackgroundVisual(string path, string location)
        {
            BitmapSource source = LoadPng(path);
            if (source != null)
                return AssetImage(source, location, "StageImage", Stretch.UniformToFill);

            var label = Label(location, 17, TextBrush);
            label.Margin = new Thickness(12);
            label.VerticalAlignment = VerticalAlignment.Bottom;
            AutomationProperties.SetAutomationId(label, "StagePlaceholder");
            return label;
        }

        private static FrameworkElement PortraitVisual(string path, string name)
        {
            BitmapSource source = LoadPng(path);
            if (source != null)
            {
                var image = AssetImage(source, name, "PortraitImage", Stretch.Uniform);
                image.Margin = new Thickness(12);
                image.MaxWidth = 200;
                image.HorizontalAlignment = HorizontalAlignment.Center;
                return image;
            }

            var label = Label(name, 20, AccentBrush);
            AutomationProperties.SetAutomationId(label, "PortraitPlaceholder");
            return new Border
            {
                Background = BackgroundBrush, CornerRadius = new CornerRadius(5),
                Padding = new Thickness(18), Margin = new Thickness(12), Child = label,
                HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center
            };
        }

        private static Image AssetImage(BitmapSource source, string name, string automationId, Stretch stretch)
        {
            var image = new Image { Source = source, Stretch = stretch };
            AutomationProperties.SetName(image, name);
            AutomationProperties.SetAutomationId(image, automationId);
            return image;
        }

        private static BitmapSource LoadPng(string relativePath)
        {
            if (relativePath == null)
                return null;
            try
            {
                using (Stream stream = File.OpenRead(Path.Combine(SessionClient.RepositoryRoot, relativePath)))
                {
                    var decoder = new PngBitmapDecoder(stream, BitmapCreateOptions.PreservePixelFormat,
                        BitmapCacheOption.OnLoad);
                    return decoder.Frames.Count > 0 ? decoder.Frames[0] : null;
                }
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (FileFormatException) { return null; }
            catch (NotSupportedException) { return null; }
            catch (COMException) { return null; }
        }

        private StackPanel EvidencePanel()
        {
            var panel = new StackPanel();
            panel.Children.Add(Label("公開済みの証拠", 22, AccentBrush));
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
                panel.Children.Add(new Border
                {
                    Background = PanelBrush, CornerRadius = new CornerRadius(5),
                    Padding = new Thickness(18), Margin = new Thickness(0, 10, 0, 0), Child = stack
                });
            }
            return panel;
        }

        private StackPanel DraftPanel(TextBlock latestReply)
        {
            var panel = new StackPanel { Margin = new Thickness(0, 22, 0, 0) };
            var heading = Label("質問の下書き", 20, AccentBrush);
            panel.Children.Add(heading);
            var input = new TextBox
            {
                AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, FontSize = 18,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto, MinHeight = 90, MaxHeight = 150,
                Background = PanelBrush, Foreground = TextBrush, CaretBrush = TextBrush,
                BorderBrush = AccentBrush, Padding = new Thickness(10), Margin = new Thickness(0, 8, 0, 8)
            };
            InputMethod.SetIsInputMethodEnabled(input, true);
            AutomationProperties.SetAutomationId(input, "QuestionDraft");
            AutomationProperties.SetLabeledBy(input, heading);
            panel.Children.Add(input);
            input.TextChanged += (sender, args) => UpdateDraftControls();
            questionDraft = input;

            var controls = new WrapPanel();
            var send = new Button
            {
                Content = "送信", IsEnabled = false, FontSize = 17,
                MinHeight = 40, Padding = new Thickness(18, 4, 18, 4), Margin = new Thickness(0, 0, 12, 0)
            };
            AutomationProperties.SetAutomationId(send, "SendQuestion");
            send.Click += (sender, args) =>
            {
                if (!send.IsEnabled)
                    return;
                string question = input.Text;
                BeginOperation("返信を待っています…", async () =>
                {
                    SessionResponse response = await client.InvestigateAsync(session, question);
                    if (closing)
                        return;
                    session = response.State;
                    latestReply.Text = response.ReplyText;
                    latestReply.Visibility = Visibility.Visible;
                    input.Clear();
                    SetStatus("");
                });
            };
            sendQuestion = send;
            controls.Children.Add(send);
            draftNotice = Label("質問は1,000文字以内で入力してください。", 16, StatusBrush);
            draftNotice.VerticalAlignment = VerticalAlignment.Center;
            controls.Children.Add(draftNotice);
            UpdateDraftControls();
            panel.Children.Add(controls);
            return panel;
        }

        private void UpdateDraftControls()
        {
            if (questionDraft == null || sendQuestion == null)
                return;
            bool idle = activeOperation == null && !closing;
            bool withinLimit = SessionClient.TextWithinLimit(questionDraft.Text, 1000);
            questionDraft.IsReadOnly = !idle;
            sendQuestion.IsEnabled = idle && withinLimit && !String.IsNullOrWhiteSpace(questionDraft.Text);
            draftNotice.Visibility = withinLimit ? Visibility.Collapsed : Visibility.Visible;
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
            questionDraft = null;
            sendQuestion = null;
            draftNotice = null;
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
            UpdateDraftControls();
            try { await activeOperation; }
            finally
            {
                activeOperation = null;
                if (!closing)
                    actions.IsEnabled = true;
                UpdateDraftControls();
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
                        : error.Code == "conversation_unavailable" || error.Code == "reply_invalid"
                            ? "返信を受け取れませんでした。下書きを保持しています。"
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
            UpdateDraftControls();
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
