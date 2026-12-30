using System;
using System.Collections.Generic;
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
using System.Windows.Threading;

namespace VoiceMystery
{
    internal sealed class MainWindow : Window
    {
        private static readonly Brush BackgroundBrush = new SolidColorBrush(Color.FromRgb(20, 25, 34));
        private static readonly Brush PanelBrush = new SolidColorBrush(Color.FromRgb(36, 45, 60));
        private static readonly Brush TextBrush = new SolidColorBrush(Color.FromRgb(242, 238, 230));
        private static readonly Brush AccentBrush = new SolidColorBrush(Color.FromRgb(179, 212, 224));
        private static readonly Brush StatusBrush = new SolidColorBrush(Color.FromRgb(255, 213, 149));

        private static readonly string[] DeductionLabels = { "人物", "方法", "動機", "最初の隠し場所" };
        private static readonly string[] DeductionFieldIds = { "Actor", "Method", "Motive", "Location" };

        private static readonly Dictionary<string, string> ElenaPortraits = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            { "normal", "normal.png" },
            { "smile", "smile.png" },
            { "surprised", "surprised.png" },
            { "worried", "worried.png" },
            { "angry", "angry.png" },
            { "thinking", "thinking.png" }
        };

        private readonly SessionClient client = new SessionClient();
        private AudioSettings audioSettings = AudioSettings.Load(AudioSettings.UserPath);
        private PublicSession pendingAutoRead;
        private bool speechIsAutomatic;
        private readonly Grid pageHost = new Grid();
        private readonly StackPanel content = new StackPanel { MaxWidth = 840 };
        private readonly WrapPanel actions = new WrapPanel { Margin = new Thickness(0, 22, 0, 0) };
        private readonly ScrollViewer scroll;
        private readonly TextBlock status;
        private readonly TextBlock diagnostics;
        private readonly Button cancelGeneration;
        private TaskCompletionSource<bool> generationCancellation;
        private PublicSession session;
        private PublicSession displayedInvestigation;
        private bool recoveringInvestigation;
        private readonly string[] deductionDraft = new string[DeductionLabels.Length];
        private string suspendedQuestion;
        private string latestInvestigationReply;
        private Button speakReply, stopSpeech;
        private TaskCompletionSource<bool> speechCancellation;
        private Task speechTask;
        private Action stopReplyPlayback;
        private TextBox questionDraft;
        private Button sendQuestion;
        private Button startRecording, stopRecording, cancelRecording, pushToTalk;
        private Button textModeButton, voiceModeButton;
        private WrapPanel recordingControls;
        private bool voiceInput;
        private Button startHandsFree, stopHandsFree;
        private string handsFreeSessionId;
        private CheckBox voiceInterruption;
        private TaskCompletionSource<bool> latestPlayback;
        private bool interruptCapture;
        private const string HandsFreeWaiting = "発話待ちです。「質問です」から話してください。";
        private TextBlock latestReplyView;
        private StackPanel evidenceView;
        private ContentControl portraitView;
        private enum PttInput { None, Mouse, Space }
        private PttInput pttInput;
        private readonly RecordingCapture recording = new RecordingCapture(new WinMmWaveInput());
        private readonly DispatcherTimer recordingTimer = new DispatcherTimer
        {
            Interval = TimeSpan.FromMilliseconds(RecordingCapture.ReleaseIntervalMilliseconds)
        };
        private TextBlock recordingNotice;
        private readonly Stopwatch recordingElapsed = new Stopwatch();
        private TaskCompletionSource<bool> sttCancellation;
        private TextBlock draftNotice;
        private HistoryView historyView;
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
            if (String.Equals(Environment.GetEnvironmentVariable("VOICEMYSTERY_SHOW_DIAGNOSTICS"), "1",
                StringComparison.Ordinal))
            {
                diagnostics = Label("", 14, AccentBrush);
                diagnostics.Background = PanelBrush;
                diagnostics.Padding = new Thickness(12, 5, 12, 5);
                AutomationProperties.SetAutomationId(diagnostics, "DeveloperDiagnostics");
                DockPanel.SetDock(diagnostics, Dock.Bottom);
                layout.Children.Add(diagnostics);
            }
            status = Label("", 16, StatusBrush);
            status.Margin = new Thickness(28, 8, 28, 16);
            status.Visibility = Visibility.Collapsed;
            AutomationProperties.SetAutomationId(status, "OperationStatus");
            var operationBar = new DockPanel();
            cancelGeneration = CreateAction("生成を取り消す", "CancelGeneration", () =>
            {
                if (generationCancellation != null && generationCancellation.TrySetResult(true))
                {
                    cancelGeneration.IsEnabled = false;
                    UpdatePortrait();
                    SetStatus("取り消しています…");
                }
            }, false);
            cancelGeneration.Visibility = Visibility.Collapsed;
            DockPanel.SetDock(cancelGeneration, Dock.Right);
            operationBar.Children.Add(cancelGeneration);
            operationBar.Children.Add(status);
            DockPanel.SetDock(operationBar, Dock.Bottom);
            layout.Children.Add(operationBar);
            content.Margin = new Thickness(28, 36, 28, 28);
            scroll = new ScrollViewer
            {
                Content = content,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled
            };
            pageHost.Children.Add(scroll);
            layout.Children.Add(pageHost);
            Content = layout;
            recordingTimer.Tick += (sender, args) =>
            {
                if (recording.IsReleasing)
                {
                    recording.RetryRelease();
                    if (recording.ReleaseFailed)
                        StopHandsFree();
                    RefreshRecordingControls();
                    TryListenHandsFree();
                }
                else if (recording.IsHandsFree)
                    PollHandsFree();
                else if (recording.IsRecording && (recording.BufferCompleted
                    || recordingElapsed.Elapsed >= TimeSpan.FromSeconds(WaveRecording.LimitSeconds)))
                    FinishRecording();
            };
            Activated += (sender, args) => UpdateDraftControls();
            Deactivated += (sender, args) =>
            {
                if (StopHandsFree() && !closing && activeOperation == null)
                    SetStatus("ハンズフリーを終了しました。");
                CancelPttHold();
            };
            client.ConnectionLost += () =>
            {
                if (activeOperation == null && session != null && ShowsInvestigation(session))
                    ShowConnectionRestart();
            };
            Closing += OnClosing;
            UpdateDiagnostics();
            ShowTitle();
        }

        private void ShowTitle()
        {
            Array.Clear(deductionDraft, 0, deductionDraft.Length);
            suspendedQuestion = null;
            voiceInput = false;
            latestInvestigationReply = null;
            ResetPage("Voice Mystery", "TitleHeading");
            AddAction("ニューゲーム（固定事件）", "NewGame", () => BeginOperation("事件を準備しています…", async () =>
            {
                SetSession(await client.SendAsync("new_game", null));
                if (!closing)
                    ShowBriefing();
            }), true);
            AddAction("新しい事件を生成する", "GenerateGame", () => ShowGameStart(true), false);
            AddAction("保存済み事件を遊ぶ", "LoadGame", () => ShowGameStart(false), false);
            AddAction("設定", "Settings", ShowSettings, false);
            AddAction("終了", "ExitGame", Close, false);
        }

        private void ShowGameStart(bool generate)
        {
            ResetPage(generate ? "新しい事件を生成する" : "保存済み事件を遊ぶ", "GameStartHeading");
            var inputs = new Dictionary<string, TextBox>();
            string[] keys = generate ? new[] { "missing_item", "actor", "method", "motive", "location" }
                : new[] { "case_id" };
            string[] labels = generate ? new[] { "紛失物（120文字）", "持出人（60文字）", "方法（100文字）",
                "動機（100文字）", "最初の保管場所（100文字）" } : new[] { "事件ID（例 CASE-002）" };
            if (generate)
                AddText("空欄の項目はおまかせです。指定内容は真相の手がかりになります。", "ConditionGuide");
            for (int i = 0; i < keys.Length; i++)
            {
                AddText(labels[i], "Label_" + keys[i]);
                var box = new TextBox { FontSize = 18, Padding = new Thickness(6) };
                AutomationProperties.SetAutomationId(box, "Input_" + keys[i]);
                AutomationProperties.SetName(box, labels[i]);
                inputs.Add(keys[i], box);
                InsertContent(box);
            }
            AddAction(generate ? "生成を開始" : "事件を開始", "ConfirmGameStart", () =>
                BeginOperation(generate ? "事件を生成しています…" : "保存済み事件を確認しています…", async () =>
                {
                    var conditions = new Dictionary<string, string>();
                    foreach (var pair in inputs)
                    {
                        if (!ValidStartInput(pair.Key, pair.Value.Text))
                        {
                            SetStatus("入力内容と文字数を確認してください。");
                            return;
                        }
                        if (pair.Value.Text.Length != 0)
                            conditions.Add(pair.Key, pair.Value.Text);
                    }
                    string caseId = generate ? null : inputs["case_id"].Text;
                    foreach (var box in inputs.Values)
                        box.IsEnabled = false;
                    try
                    {
                        var result = await WithGenerationCancellation((cancel, done) =>
                            client.StartGameAsync(conditions, caseId, cancel, ShowFallbackAsync));
                        SetSession(result);
                        if (!closing)
                        {
                            ShowBriefing();
                            if (generate && result.ScenarioId == "CASE-001")
                                SetStatus("シナリオの生成に失敗したため、固定事件に切り替えます。");
                        }
                    }
                    catch (SessionRejectedException error)
                    {
                        if (closing)
                            return;
                        if (error.Code == "cancelled")
                            ShowTitle();
                        SetStatus(error.Code == "cancelled" ? "事件の開始を取り消しました。"
                            : error.Code == "generation_disabled" ? "実APIが無効のため生成できません。"
                            : error.Code == "stored_scenario_invalid" ? "保存済み事件が見つからないか、内容を確認できません。"
                            : error.Code == "invalid_request" ? "入力内容を確認してください。"
                            : "事件を開始できませんでした。");
                    }
                    finally
                    {
                        foreach (var box in inputs.Values)
                            box.IsEnabled = true;
                    }
                }), true);
            AddAction("タイトルに戻る", "GameStartBack", ShowTitle, false);
        }

        private static bool ValidStartInput(string key, string text)
        {
            if (key == "case_id")
                return System.Text.RegularExpressions.Regex.IsMatch(text, @"\ACASE-[0-9]{3}\z")
                    && text != "CASE-000" && text != "CASE-001";
            int limit = key == "missing_item" ? 120 : key == "actor" ? 60 : 100;
            return text.Length == 0 || (!String.IsNullOrWhiteSpace(text)
                && SessionClient.TextWithinLimit(text, limit) && !Array.Exists(text.ToCharArray(), Char.IsControl));
        }

        private async Task<bool> ShowFallbackAsync(string text)
        {
            if (closing)
                return false;
            SetStatus(text);
            await Dispatcher.Yield(DispatcherPriority.Loaded);
            return !closing && IsVisible && WindowState != WindowState.Minimized && status.IsVisible
                && status.IsArrangeValid && status.ActualHeight > 0 && status.ActualWidth > 0
                && status.Text == text;
        }

        private void ShowSettings()
        {
            ResetPage("設定", "SettingsHeading");
            AddText("事件形式　固定・新規生成・保存済み", "ScenarioSetting");
            AddText("対話形式　テキスト・音声", "InputSetting");
            var volume = Label("", 19, TextBrush);
            AutomationProperties.SetAutomationId(volume, "AudioVolumeValue");
            Action displayVolume = () => volume.Text = "音量 " + audioSettings.Volume + " / 100";
            displayVolume();
            InsertContent(volume);
            var slider = new Slider
            {
                Minimum = 0, Maximum = 100, Value = audioSettings.Volume, TickFrequency = 1,
                IsSnapToTickEnabled = true, SmallChange = 1, LargeChange = 10, MaxWidth = 420,
                HorizontalAlignment = HorizontalAlignment.Stretch, Margin = new Thickness(0, 8, 0, 12)
            };
            AutomationProperties.SetAutomationId(slider, "AudioVolume");
            AutomationProperties.SetLabeledBy(slider, volume);
            slider.ValueChanged += (sender, args) =>
            {
                ApplyAudioSettings(new AudioSettings((int)slider.Value, audioSettings.AutoRead));
                displayVolume();
            };
            InsertContent(slider);
            InsertContent(CreateAutoReadToggle("AutoReadSetting"));

            var stt = Label("STTの設定を確認しています…", 19, TextBrush);
            var tts = Label("TTSの設定を確認しています…", 19, TextBrush);
            AutomationProperties.SetAutomationId(stt, "SttProviderStatus");
            AutomationProperties.SetAutomationId(tts, "TtsProviderStatus");
            InsertContent(stt);
            InsertContent(tts);
            AddAction("タイトルに戻る", "SettingsBack", ShowTitle, true);
            BeginOperation("", async () =>
            {
                VoiceStatus voice = await client.GetVoiceStatusAsync();
                if (!closing)
                {
                    stt.Text = FormatVoiceStatus("音声認識（STT）", voice.Stt);
                    tts.Text = FormatVoiceStatus("読み上げ（TTS）", voice.Tts);
                }
            });
        }

        private CheckBox CreateAutoReadToggle(string automationId)
        {
            var toggle = new CheckBox
            {
                Content = "自動読み上げ", IsChecked = audioSettings.AutoRead, FontSize = 17,
                Foreground = TextBrush, Margin = new Thickness(0, 10, 12, 10)
            };
            AutomationProperties.SetAutomationId(toggle, automationId);
            RoutedEventHandler update = (sender, args) =>
                ApplyAudioSettings(new AudioSettings(audioSettings.Volume, toggle.IsChecked == true));
            toggle.Checked += update;
            toggle.Unchecked += update;
            return toggle;
        }

        private void ApplyAudioSettings(AudioSettings settings)
        {
            audioSettings = settings;
            if (!settings.AutoRead)
            {
                pendingAutoRead = null;
                if (speechIsAutomatic)
                    StopSpeech(true);
            }
            if (!settings.Save(AudioSettings.UserPath))
                SetStatus("音声設定を保存できませんでした。この起動中は変更した設定を使います。");
        }

        private static string FormatVoiceStatus(string label, VoiceProviderStatus status)
        {
            string provider = status.Provider == "openai" ? "OpenAI"
                : status.Provider == "elevenlabs" ? "ElevenLabs" : "未確認";
            string configuration = status.Settings == "configured" ? "設定あり"
                : status.Settings == "not_configured" ? "未設定" : "設定を確認できません";
            string availability;
            switch (status.Availability)
            {
                case "available": availability = "\u5229\u7528\u53ef\uff08\u8a2d\u5b9a\u30fb\u5b9f\u884c\u8a31\u53ef\u3042\u308a\uff09"; break;
                case "test_available": availability = "利用可（テスト接続）"; break;
                case "not_configured": availability = "利用不可（未設定）"; break;
                case "execution_disabled": availability = "利用不可（実行無効）"; break;
                case "not_connected": availability = "利用不可（未接続）"; break;
                case "unsupported_provider": availability = "利用不可（非対応の設定）"; break;
                default: availability = "利用不可（設定確認エラー）"; break;
            }
            return label + "　" + provider + "　" + configuration + "　" + availability;
        }

        private void ShowBriefing()
        {
            ResetPage(session.Title, "BriefingHeading");
            AddText(session.ScenarioId, "ScenarioId");
            AddText(session.Location, "ScenarioLocation");
            AddText(session.Overview, "ScenarioOverview");
            AddAction("調査開始", "StartInvestigation", () => BeginOperation("調査を開始しています…", async () =>
            {
                SetSession(await client.SendAsync("start_investigation", session));
                if (!closing)
                    ShowInvestigation();
            }), true);
            AddReturnAction();
        }

        private void ShowInvestigation()
        {
            ResetPage(session.Title, "InvestigationHeading");
            var evidence = new StackPanel();
            PopulateEvidence(evidence);
            InsertContent(InvestigationColumns(ScenePanel(), evidence));
            var latestReply = Label(latestInvestigationReply ?? "", 19, TextBrush);
            latestReply.Visibility = latestInvestigationReply == null ? Visibility.Collapsed : Visibility.Visible;
            latestReply.Margin = new Thickness(0, 20, 0, 0);
            AutomationProperties.SetAutomationId(latestReply, "LatestReply");
            InsertContent(latestReply);
            var voiceControls = new WrapPanel();
            speakReply = CreateAction("読み上げ", "SpeakReply", SpeakReply, false);
            stopSpeech = CreateAction("停止", "StopSpeech", () => StopSpeech(true), false);
            voiceControls.Children.Add(speakReply);
            voiceControls.Children.Add(stopSpeech);
            voiceControls.Children.Add(CreateAutoReadToggle("AutoReadInvestigation"));
            InsertContent(voiceControls);
            latestReplyView = latestReply;
            evidenceView = evidence;
            InsertContent(DraftPanel());
            AddAction("ヒント", "GetHint", () => BeginOperation("ヒントを確認しています…", async () =>
            {
                string hint = await client.GetHintAsync(session);
                if (!closing)
                    SetStatus(hint);
            }), false);
            AddAction("会話履歴", "OpenHistory", OpenHistory, false);
            AddAction("最終推理へ", "StartDeduction", StartDeduction, true);
            AddReturnAction();
            displayedInvestigation = session;
            UpdateDraftControls();
        }

        private void SpeakReply()
        {
            if (speakReply.IsEnabled)
                SpeakTurn(session.TurnCount);
        }

        private void SpeakTurn(int turn)
        {
            StartSpeech(turn, automatic: false);
        }

        private async void StartSpeech(int turn, bool automatic)
        {
            PublicSession owner = session;
            if (closing || activeOperation != null || (recording.IsRecording && !recording.IsHandsFree) || owner == null
                || !ReferenceEquals(owner, displayedInvestigation) || turn < 1 || turn > owner.TurnCount)
                return;

            HistoryView view = historyView;
            Task previous = speechTask;
            StopSpeech();
            var cancellation = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            speechCancellation = cancellation;
            speechIsAutomatic = automatic;
            if (recording.IsHandsFree)
            {
                recording.Cancel();
                RefreshRecordingControls();
            }
            SetStatus("読み上げ音声を生成しています…");
            UpdateDraftControls();
            speechTask = PlayReplyAsync(previous, owner, view, turn, cancellation);
            try { await speechTask; }
            finally
            {
                if (ReferenceEquals(speechCancellation, cancellation))
                {
                    speechTask = null;
                    speechCancellation = null;
                    speechIsAutomatic = false;
                    UpdateDraftControls();
                    TryListenHandsFree();
                }
            }
        }

        private bool IsCurrentSpeech(PublicSession owner, HistoryView view, TaskCompletionSource<bool> cancellation)
        {
            return !cancellation.Task.IsCompleted && OwnsSpeechView(owner, view, cancellation);
        }

        private bool OwnsSpeechView(PublicSession owner, HistoryView view, TaskCompletionSource<bool> cancellation)
        {
            return ShowsInvestigation(owner) && ReferenceEquals(owner, displayedInvestigation)
                && ReferenceEquals(speechCancellation, cancellation)
                && ReferenceEquals(historyView, view) && (!recording.IsRecording || interruptCapture);
        }

        private bool ShowsInvestigation(PublicSession owner)
        {
            return !closing && session != null && session.Id == owner.Id && session.Version == owner.Version
                && session.Phase == "INVESTIGATING" && questionDraft != null;
        }

        private async Task PlayReplyAsync(Task previous, PublicSession owner, HistoryView view, int turn,
            TaskCompletionSource<bool> cancellation)
        {
            try
            {
                if (previous != null)
                    await previous;
                while (recording.IsReleasing && IsCurrentSpeech(owner, view, cancellation))
                    await Task.Delay(RecordingCapture.ReleaseIntervalMilliseconds);
                if (!IsCurrentSpeech(owner, view, cancellation))
                    return;
                if (recording.ReleaseFailed)
                {
                    SetStatus("マイクを解放できなかったため読み上げを開始できません。");
                    return;
                }
                PlaybackAudio audio = await client.SynthesizeAsync(owner, turn, cancellation.Task);
                if (!IsCurrentSpeech(owner, view, cancellation))
                    return;
                if (audio == null)
                {
                    SetStatus("読み上げを取り消しました。");
                    return;
                }
                await ReplyPlayback.PlayAsync(audio, audioSettings.Volume, cancellation.Task, () => IsCurrentSpeech(owner, view, cancellation),
                    () =>
                    {
                        SetStatus("読み上げ中です…");
                        if (view == null && turn == owner.TurnCount)
                        {
                            latestPlayback = cancellation;
                            TryListenHandsFree();
                        }
                    },
                    () =>
                    {
                        if (ReferenceEquals(latestPlayback, cancellation))
                        {
                            latestPlayback = null;
                            ReleaseInterruptCapture();
                        }
                    },
                    stop => stopReplyPlayback = stop);
                if (IsCurrentSpeech(owner, view, cancellation))
                    SetStatus("");
            }
            catch (SessionRejectedException error)
            {
                if (IsCurrentSpeech(owner, view, cancellation))
                    SetStatus(error.Code == "tts_timeout"
                        ? "読み上げ音声の生成がタイムアウトしました。もう一度試せます。"
                        : error.Code == "tts_unavailable" ? "読み上げは利用できません。テキストで調査を続けられます。"
                        : "読み上げ音声を取得できませんでした。テキストで調査を続けられます。");
            }
            catch (SessionConnectionException)
            {
                // A pending navigation or question owns its own connection recovery.
                if (activeOperation == null && ShowsInvestigation(owner))
                    ShowConnectionRestart();
            }
            catch (Exception)
            {
                if (IsCurrentSpeech(owner, view, cancellation))
                    SetStatus("読み上げができませんでした。テキストで調査を続けられます。");
            }
        }

        private void StopSpeech(bool showStatus = false)
        {
            pendingAutoRead = null;
            if (speechCancellation != null && speechCancellation.TrySetResult(true))
            {
                if (stopReplyPlayback != null)
                    stopReplyPlayback();
                if (showStatus)
                    SetStatus("読み上げを停止しました。");
                UpdateDraftControls();
            }
        }

        private void StartDeduction()
        {
            if (historyView != null || questionDraft == null)
                return;
            BeginOperation("最終推理を開いています…", async () =>
            {
                string draft = questionDraft.Text;
                SetSession(await client.SendAsync("start_deduction", session));
                if (!closing)
                {
                    suspendedQuestion = draft;
                    ShowDeduction(false);
                }
            });
        }

        private void ShowDeduction(bool review)
        {
            ResetPage(review ? "回答の確認" : "最終推理", review ? "DeductionReviewHeading" : "DeductionHeading");
            for (int i = 0; i < DeductionLabels.Length; i++)
            {
                int field = i;
                string automationId = "Deduction" + DeductionFieldIds[field];
                var heading = Label(DeductionLabels[field], 20, AccentBrush);
                heading.Margin = new Thickness(0, 16, 0, 0);
                InsertContent(heading);

                string answer = deductionDraft[field] ?? "";
                if (review)
                {
                    AddText(String.IsNullOrWhiteSpace(answer) ? "未回答" : answer, automationId + "Review");
                    continue;
                }

                var input = new TextBox
                {
                    Text = answer, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, FontSize = 18,
                    VerticalScrollBarVisibility = ScrollBarVisibility.Auto, MinHeight = 56, MaxHeight = 140,
                    Background = PanelBrush, Foreground = TextBrush, CaretBrush = TextBrush,
                    BorderBrush = AccentBrush, Padding = new Thickness(10), Margin = new Thickness(0, 8, 0, 0)
                };
                InputMethod.SetIsInputMethodEnabled(input, true);
                AutomationProperties.SetAutomationId(input, automationId + "Input");
                AutomationProperties.SetLabeledBy(input, heading);
                input.TextChanged += (sender, args) => deductionDraft[field] = input.Text;
                InsertContent(input);
            }

            if (review)
            {
                AddAction("回答を解析", "EvaluateDeduction", EvaluateDeduction, true);
                AddAction("入力に戻る", "EditDeduction", () => ShowDeduction(false), false);
            }
            else
                AddAction("回答を確認", "ReviewDeduction", () => ShowDeduction(true), true);
            AddAction("調査に戻る", "ReturnToInvestigation", ReturnToInvestigation, false);
            AddReturnAction();
        }

        private void EvaluateDeduction()
        {
            foreach (string answer in deductionDraft)
            {
                if (!SessionClient.TextWithinLimit(answer ?? "", SessionClient.DeductionAnswerLimit))
                {
                    SetStatus("回答は1項目あたり1,000文字以内で入力してください。");
                    return;
                }
            }
            BeginOperation("回答を解析しています…", async () =>
            {
                SessionResponse response = await WithGenerationCancellation(
                    (cancellation, ended) => client.EvaluateDeductionAsync(session, deductionDraft, cancellation, ended));
                if (closing)
                    return;
                if (response == null || response.ProposalId == null)
                {
                    if (response != null)
                    {
                        SetSession(response.State);
                        ShowDeduction(true);
                    }
                    SetStatus("解析を取り消しました。入力内容を保持しています。");
                    return;
                }
                SetSession(response.State);
                ShowDeductionInterpretation(response);
            });
        }

        private void ShowDeductionInterpretation(SessionResponse evaluation)
        {
            ResetPage("解釈の確認", "DeductionInterpretationHeading");
            bool incomplete = false;
            for (int i = 0; i < DeductionLabels.Length; i++)
            {
                string fieldId = "Deduction" + DeductionFieldIds[i];
                string original = deductionDraft[i];
                bool unanswered = String.IsNullOrWhiteSpace(original);
                string interpreted = evaluation.Interpretation[i];
                AddText(DeductionLabels[i], fieldId + "Heading");
                AddText(unanswered ? "未回答" : original, fieldId + "Original");
                AddText("解釈　" + (interpreted ?? (unanswered ? "未回答" : "特定できず")), fieldId + "Interpretation");
                incomplete |= interpreted == null;
            }
            if (incomplete)
                AddText("未回答または特定できなかった項目は0点になります。", "DeductionIncompleteNotice");

            AddAction("推理を確定", "CommitDeduction", () => BeginOperation("推理を確定しています…", async () =>
            {
                SessionResponse result = await client.ResolveDeductionAsync(session, evaluation.ProposalId, true);
                SetSession(result.State);
                if (closing)
                    return;
                if (session.Phase == "RESULT")
                    ShowEnding(result);
                else
                {
                    ShowDeduction(true);
                    SetStatus("推理は確定されませんでした。入力内容を保持しています。");
                }
            }), true);
            AddAction("入力に戻る", "CancelDeduction", () => CancelDeduction(evaluation.ProposalId, false), false);
            AddAction("調査に戻る", "ResumeFromEvaluation", () => CancelDeduction(evaluation.ProposalId, true), false);
            AddReturnAction();
        }

        private void ShowEnding(SessionResponse result)
        {
            EndingDetails ending = result.Ending;
            ResetPage(ending.Title, "EndingHeading");
            AddText(result.Score.Value + " / 100 点", "DeductionScore");
            AddText(ending.Text, "EndingText");
            for (int i = 0; i < DeductionLabels.Length; i++)
            {
                EndingItem item = ending.Items[i];
                string id = "Ending" + DeductionFieldIds[i];
                AddText(DeductionLabels[i] + "　" + (item.Correct ? "正解" : "不正解"), id + "Verdict");
                AddText("真相　" + item.TruthLabel, id + "Truth");
                foreach (EndingEvidence evidence in item.Evidence)
                    AddText("根拠（" + (evidence.Acquired ? "取得済み" : "未取得") + "）　" + evidence.Title
                        + "\n" + evidence.Text, id + "Evidence");
            }
            AddText("真相の要約", "EndingSummaryHeading");
            AddText(ending.TruthSummary, "EndingSummary");
            AddText("未取得の必須証拠", "EndingMissingHeading");
            if (ending.Missing.Count == 0)
                AddText("未取得の必須証拠はありません", "EndingMissingEmpty");
            foreach (EndingEvidence evidence in ending.Missing)
                AddText(evidence.Title + "\n" + evidence.Text, "EndingMissingClue");
            AddReturnAction();
            AddAction("次の事件を選ぶ", "ReplayEnding", () => BeginOperation("事件を終了しています…", async () =>
            {
                await client.SendAsync("close_game", session);
                SetSession(null);
                if (!closing)
                    ShowTitle();
            }), true);
        }

        private void CancelDeduction(string proposalId, bool resumeInvestigation)
        {
            BeginOperation("解析結果を取り消しています…", async () =>
            {
                SetSession((await client.ResolveDeductionAsync(session, proposalId, false)).State);
                if (closing)
                    return;
                ShowDeduction(false);
                if (resumeInvestigation)
                {
                    SetSession(await client.SendAsync("return_to_investigation", session));
                    if (!closing)
                        ShowInvestigation();
                }
            });
        }

        private void ReturnToInvestigation()
        {
            BeginOperation("調査に戻っています…", async () =>
            {
                SetSession(await client.SendAsync("return_to_investigation", session));
                if (!closing)
                    ShowInvestigation();
            });
        }

        protected override void OnPreviewKeyDown(KeyEventArgs args)
        {
            if (args.Key == Key.Escape && pttInput != PttInput.None)
            {
                args.Handled = true;
                CancelPttHold();
                return;
            }

            if (args.Key == Key.L && Keyboard.Modifiers == ModifierKeys.Control && questionDraft != null)
            {
                args.Handled = true;
                OpenHistory();
            }
            base.OnPreviewKeyDown(args);
        }

        private void OpenHistory()
        {
            if (questionDraft == null || historyView != null)
                return;
            BeginOperation("会話履歴を取得しています…", async () =>
            {
                HistoryPage page = await client.GetHistoryAsync(session, null);
                if (closing)
                    return;
                historyView = new HistoryView(page, LoadEarlierHistory, CloseHistory, SpeakTurn, () => StopSpeech(true));
                historyView.SetBusy(true);
                scroll.Visibility = Visibility.Hidden;
                pageHost.Children.Add(historyView);
                historyView.ShowLatest();
                SetStatus("");
            });
        }

        private void LoadEarlierHistory()
        {
            HistoryView view = historyView;
            if (view == null || !view.BeforeTurn.HasValue)
                return;
            BeginOperation("以前の会話を取得しています…", async () =>
            {
                HistoryPage page = await client.GetHistoryAsync(session, view.BeforeTurn);
                if (!closing)
                {
                    view.AddEarlier(page);
                    SetStatus("");
                }
            });
        }

        private void CloseHistory()
        {
            if (activeOperation != null || closing || recording.IsRecording)
                return;
            RemoveHistory();
            SetStatus("");
            UpdateDraftControls();
            questionDraft.Focus();
        }

        private void RemoveHistory()
        {
            if (historyView == null)
                return;
            StopSpeech();
            pageHost.Children.Remove(historyView);
            historyView = null;
            scroll.Visibility = Visibility.Visible;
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
            stage.Children.Add(BackgroundVisual(background, session.Location));
            portraitView = new ContentControl
            {
                HorizontalContentAlignment = HorizontalAlignment.Stretch,
                VerticalContentAlignment = VerticalAlignment.Stretch
            };
            stage.Children.Add(portraitView);
            UpdatePortrait();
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

        private void UpdatePortrait(string expression = null)
        {
            if (portraitView == null || session == null || session.Phase != "INVESTIGATING")
                return;

            BitmapSource source = null;
            if (session.Character.PortraitAssetId == "portrait_elena_normal")
            {
                string selected = expression ?? session.ExpressionId;
                string fileName;
                if (ElenaPortraits.TryGetValue(selected, out fileName))
                    source = LoadPng(Path.Combine("assets", "characters", "elena", fileName));
                if (source == null && selected != "normal")
                    source = LoadPng(Path.Combine("assets", "characters", "elena", ElenaPortraits["normal"]));
            }
            portraitView.Content = PortraitVisual(source, session.Character.Name);
        }

        private static FrameworkElement PortraitVisual(BitmapSource source, string name)
        {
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

        private void PopulateEvidence(StackPanel panel)
        {
            panel.Children.Clear();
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
        }

        private StackPanel DraftPanel()
        {
            var panel = new StackPanel { Margin = new Thickness(0, 22, 0, 0) };
            var heading = Label("質問の下書き", 20, AccentBrush);
            panel.Children.Add(heading);
            var input = new TextBox
            {
                Text = suspendedQuestion ?? "", AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, FontSize = 18,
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
                    PublicSession owner = session;
                    await WithGenerationCancellation((cancellation, ended) =>
                        InvestigateWithPortraitAsync(owner, question, cancellation, ended, clearDraft: true));
                });
            };
            sendQuestion = send;
            controls.Children.Add(send);
            textModeButton = CreateAction("テキスト入力", "TextInputMode", () => SwitchInputMode(false), false);
            voiceModeButton = CreateAction("音声入力", "VoiceInputMode", () => SwitchInputMode(true), false);
            controls.Children.Add(textModeButton);
            controls.Children.Add(voiceModeButton);
            recordingControls = new WrapPanel();
            startRecording = CreateAction("録音開始", "StartRecording", StartRecording, false);
            stopRecording = CreateAction("停止して文字起こし", "StopRecording", FinishRecording, false);
            cancelRecording = CreateAction("取消", "CancelRecording", CancelRecording, false);
            recordingControls.Children.Add(startRecording);
            recordingControls.Children.Add(stopRecording);
            pushToTalk = CreatePushToTalkButton();
            recordingControls.Children.Add(pushToTalk);
            recordingControls.Children.Add(cancelRecording);
            startHandsFree = CreateAction("ハンズフリー開始", "StartHandsFree", StartHandsFree, false);
            stopHandsFree = CreateAction("ハンズフリー終了", "StopHandsFree", () =>
            {
                if (StopHandsFree())
                    SetStatus("ハンズフリーを終了しました。");
            }, false);
            recordingControls.Children.Add(startHandsFree);
            recordingControls.Children.Add(stopHandsFree);
            voiceInterruption = new CheckBox
            {
                Content = "ヘッドホン使用・音声割り込み",
                Foreground = TextBrush,
                FontSize = 17,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 12, 10)
            };
            AutomationProperties.SetAutomationId(voiceInterruption, "VoiceInterruption");
            voiceInterruption.Checked += (sender, args) => TryListenHandsFree();
            voiceInterruption.Unchecked += (sender, args) => ReleaseInterruptCapture();
            recordingControls.Children.Add(voiceInterruption);
            draftNotice = Label("質問は1,000文字以内で入力してください。", 16, StatusBrush);
            draftNotice.VerticalAlignment = VerticalAlignment.Center;
            controls.Children.Add(draftNotice);
            panel.Children.Add(controls);
            panel.Children.Add(recordingControls);
            recordingNotice = Label("", 16, StatusBrush);
            AutomationProperties.SetAutomationId(recordingNotice, "RecordingCleanupStatus");
            panel.Children.Add(recordingNotice);
            UpdateDraftControls();
            return panel;
        }

        private async Task<bool> InvestigateWithPortraitAsync(PublicSession owner, string question, Task cancellation,
            Action ended, bool clearDraft = false)
        {
            ContentControl view = portraitView;
            TextBox draft = questionDraft;
            UpdatePortrait("thinking");
            try
            {
                SessionResponse response = await client.InvestigateAsync(owner, question, cancellation, ended);
                if (closing || !ReferenceEquals(view, portraitView) || !ReferenceEquals(owner, session)
                    || !ReferenceEquals(draft, questionDraft))
                    return false;
                if (response == null || response.ReplyText == null)
                {
                    SetStatus("質問は確定されませんでした。下書きを保持しています。");
                    return false;
                }
                if (!response.State.IsNextInvestigationTurn(owner))
                {
                    await client.AbortAsync();
                    throw new SessionConnectionException();
                }

                string nextDraft = clearDraft ? "" : draft.Text;
                try
                {
                    ShowConfirmedReply(response);
                    if (clearDraft)
                        draft.Clear();
                    if (audioSettings.AutoRead && response.IsNewTurn)
                        pendingAutoRead = response.State;
                    return true;
                }
                catch (Exception)
                {
                    // The engine already confirmed the turn. Rebuild from the authoritative state.
                }
                await RecoverInvestigationDisplayAsync(response, question, nextDraft);
                return true;
            }
            finally
            {
                if (!closing && ReferenceEquals(view, portraitView) && ReferenceEquals(owner, session))
                    UpdatePortrait();
            }
        }

        private void ShowConfirmedReply(SessionResponse response)
        {
            displayedInvestigation = null;
            SetSession(response.State);
            PopulateEvidence(evidenceView);
            latestInvestigationReply = response.ReplyText;
            latestReplyView.Text = latestInvestigationReply;
            latestReplyView.Visibility = Visibility.Visible;
            SetStatus("");
            displayedInvestigation = session;
        }

        private async Task RecoverInvestigationDisplayAsync(SessionResponse confirmed, string question, string draft)
        {
            PublicSession viewSession = session;
            ContentControl view = portraitView;
            bool interruptionEnabled = voiceInterruption != null && voiceInterruption.IsChecked == true;
            recoveringInvestigation = true;
            try
            {
                StopHandsFree();
                UpdateDraftControls();
                SetStatus("確定済みの調査状態を再同期しています…");
                SessionResponse recovered = await client.RecoverInvestigationAsync(confirmed, question);
                if (closing || !ReferenceEquals(viewSession, session) || !ReferenceEquals(view, portraitView))
                    return;

                portraitView = null;
                SetSession(recovered.State);
                latestInvestigationReply = recovered.ReplyText;
                suspendedQuestion = draft;
                ShowInvestigation();
                voiceInterruption.IsChecked = interruptionEnabled;
                return;
            }
            catch (Exception)
            {
                // The connection cannot restore a trustworthy investigation display.
            }
            finally
            {
                recoveringInvestigation = false;
            }
            await client.AbortAsync();
            throw new SessionConnectionException();
        }

        private Button CreatePushToTalkButton()
        {
            var button = CreateAction("押して話す", "PushToTalk", () => { }, false);
            button.PreviewMouseLeftButtonDown += (sender, args) =>
            {
                args.Handled = true;
                if (pttInput != PttInput.None || !button.IsEnabled)
                    return;
                button.Focus();
                if (button.CaptureMouse())
                    StartPttHold(PttInput.Mouse);
            };
            button.PreviewMouseLeftButtonUp += (sender, args) =>
            {
                if (pttInput == PttInput.Mouse)
                {
                    args.Handled = true;
                    FinishRecording();
                }
            };
            button.LostMouseCapture += (sender, args) =>
            {
                if (pttInput == PttInput.Mouse && !button.IsMouseCaptured)
                    CancelPttHold();
            };
            button.PreviewKeyDown += (sender, args) =>
            {
                if (args.Key != Key.Space)
                    return;
                args.Handled = true;
                if (button.IsKeyboardFocused && !args.IsRepeat && pttInput == PttInput.None && button.IsEnabled)
                    StartPttHold(PttInput.Space);
            };
            button.PreviewKeyUp += (sender, args) =>
            {
                if (args.Key == Key.Space)
                {
                    args.Handled = true;
                    if (pttInput == PttInput.Space)
                        FinishRecording();
                }
            };
            button.LostKeyboardFocus += (sender, args) =>
            {
                if (pttInput == PttInput.Space)
                    CancelPttHold();
            };
            return button;
        }

        private void StartPttHold(PttInput input)
        {
            pttInput = input;
            if (!TryStartRecording("録音中です。離すと文字起こしを始めます。"))
                EndPttHold();
        }

        private void CancelPttHold()
        {
            if (pttInput != PttInput.None)
                CancelRecording();
        }

        private bool EndPttHold()
        {
            PttInput held = pttInput;
            pttInput = PttInput.None;
            if (held == PttInput.Mouse && pushToTalk.IsMouseCaptured)
                pushToTalk.ReleaseMouseCapture();
            return held != PttInput.None;
        }

        private void StartHandsFree()
        {
            if (!startHandsFree.IsEnabled)
                return;
            handsFreeSessionId = session.Id;
            TryListenHandsFree();
        }

        private void TryListenHandsFree()
        {
            bool duringPlayback = latestPlayback != null && ReferenceEquals(latestPlayback, speechCancellation)
                && !latestPlayback.Task.IsCompleted && voiceInterruption != null && voiceInterruption.IsChecked == true;
            if (handsFreeSessionId == null || !voiceInput || !IsActive || closing || activeOperation != null
                || (speechCancellation != null && !duringPlayback) || sttCancellation != null
                || questionDraft == null || historyView != null
                || session == null || session.Id != handsFreeSessionId || session.Phase != "INVESTIGATING"
                || !recording.CanStart)
                return;

            try
            {
                recording.StartHandsFree();
                interruptCapture = duringPlayback;
                if (!duringPlayback)
                    SetStatus(HandsFreeWaiting);
            }
            catch (InvalidOperationException)
            {
                StopHandsFree();
                SetStatus("マイクを使用できませんでした。");
            }
            RefreshRecordingControls();
        }

        private void ReleaseInterruptCapture()
        {
            if (!interruptCapture)
                return;
            interruptCapture = false;
            recording.Cancel();
            RefreshRecordingControls();
        }

        private bool StopHandsFree()
        {
            if (handsFreeSessionId == null)
                return false;
            handsFreeSessionId = null;
            interruptCapture = false;
            CancelRecording();
            return true;
        }

        private void PollHandsFree()
        {
            bool wasSpeaking = recording.IsSpeaking;
            byte[] wav;
            try
            {
                wav = recording.PollHandsFree();
            }
            catch (InvalidOperationException)
            {
                StopHandsFree();
                SetStatus("マイクの入力が途切れました。");
                return;
            }
            if (interruptCapture && (recording.IsSpeaking || wav != null))
            {
                // Transfer the live capture before closing the player so it retains the leading audio.
                interruptCapture = false;
                StopSpeech();
            }
            if (wav != null)
            {
                recording.Cancel();
                RefreshRecordingControls();
                if (recording.ReleaseFailed)
                    StopHandsFree();
                else
                    SubmitRecordedAudio(wav, true, handsFree: true);
            }
            else if (wasSpeaking != recording.IsSpeaking)
                SetStatus(recording.IsSpeaking ? "発話中です。" : HandsFreeWaiting);
        }

        private void SwitchInputMode(bool useVoice)
        {
            if (closing || recoveringInvestigation || historyView != null || questionDraft == null || voiceInput == useVoice)
                return;

            StopSpeech(true);
            voiceInput = useVoice;
            if (!voiceInput)
            {
                if (!StopHandsFree())
                    CancelRecording();
                questionDraft.Focus();
            }
            UpdateDraftControls();
        }

        private void UpdateDraftControls()
        {
            if (questionDraft == null || sendQuestion == null)
                return;
            bool manualRecording = recording.IsRecording && !recording.IsHandsFree;
            bool idle = activeOperation == null && !closing && historyView == null && !manualRecording;
            if (speakReply != null)
            {
                speakReply.IsEnabled = idle && speechCancellation == null && session != null
                    && ReferenceEquals(session, displayedInvestigation) && session.TurnCount > 0
                    && !String.IsNullOrWhiteSpace(latestInvestigationReply);
                stopSpeech.IsEnabled = !closing && speechCancellation != null && !speechCancellation.Task.IsCompleted;
            }
            bool canStopSpeech = !closing && speechCancellation != null && !speechCancellation.Task.IsCompleted;
            if (historyView != null)
                historyView.SetSpeechActive(canStopSpeech);
            if (recordingControls != null)
            {
                bool canSwitch = !closing && !recoveringInvestigation && historyView == null;
                textModeButton.IsEnabled = canSwitch && voiceInput;
                voiceModeButton.IsEnabled = canSwitch && !voiceInput;
                voiceInterruption.IsEnabled = canSwitch;
                recordingControls.Visibility = voiceInput ? Visibility.Visible : Visibility.Collapsed;
                bool canRecord = voiceInput && idle && handsFreeSessionId == null
                    && sttCancellation == null && recording.CanStart;
                startRecording.IsEnabled = canRecord;
                stopRecording.IsEnabled = !closing && manualRecording && pttInput == PttInput.None;
                pushToTalk.IsEnabled = canRecord || (!closing && manualRecording && pttInput != PttInput.None);
                cancelRecording.IsEnabled = !closing && handsFreeSessionId == null && (manualRecording
                    || (sttCancellation != null && !sttCancellation.Task.IsCompleted));
                startHandsFree.IsEnabled = canRecord && IsActive && speechCancellation == null;
                stopHandsFree.IsEnabled = !closing && handsFreeSessionId != null;
            }
            if (recordingNotice != null)
            {
                recordingNotice.Text = recording.ReleaseFailed
                    ? "マイクを解放できませんでした。この起動中は録音を再開できません。"
                    : recording.IsReleasing ? "マイクを解放しています。録音の再開をお待ちください。" : "";
                recordingNotice.Visibility = recordingNotice.Text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
            }
            bool withinLimit = SessionClient.TextWithinLimit(questionDraft.Text, 1000);
            questionDraft.IsReadOnly = !idle;
            sendQuestion.IsEnabled = idle && withinLimit && !String.IsNullOrWhiteSpace(questionDraft.Text);
            draftNotice.Visibility = withinLimit ? Visibility.Collapsed : Visibility.Visible;
        }

        private void SetRecordingStatus(string message)
        {
            SetStatus(recording.CanStart ? message + "もう一度録音できます。" : message);
        }

        private void StartRecording()
        {
            if (startRecording.IsEnabled)
                TryStartRecording("録音中です。停止または取消ができます。");
        }

        private bool TryStartRecording(string message)
        {
            if (closing || activeOperation != null || historyView != null || handsFreeSessionId != null || !recording.CanStart)
                return false;
            try
            {
                StopSpeech();
                recording.Start();
                recordingElapsed.Restart();
                recordingTimer.Start();
                actions.IsEnabled = false;
                SetStatus(message);
            }
            catch (InvalidOperationException)
            {
                SetRecordingStatus("マイクを使用できませんでした。テキストで調査を続けられます。");
            }
            RefreshRecordingControls();
            return recording.IsRecording;
        }

        private void RefreshRecordingControls()
        {
            recordingTimer.Interval = TimeSpan.FromMilliseconds(recording.IsHandsFree
                ? SpeechDetector.FrameMilliseconds * 2 : RecordingCapture.ReleaseIntervalMilliseconds);
            if (recording.IsRecording || recording.IsReleasing)
                recordingTimer.Start();
            else
                recordingTimer.Stop();
            UpdateDraftControls();
        }

        private void CancelRecording()
        {
            EndPttHold();
            if (recording.Cancel())
            {
                recordingElapsed.Stop();
                actions.IsEnabled = !closing;
                SetRecordingStatus("録音を取り消しました。");
            }
            if (sttCancellation != null && sttCancellation.TrySetResult(true))
                UpdatePortrait();
            RefreshRecordingControls();
        }

        private void FinishRecording()
        {
            // Both the button and the limit run on the dispatcher and consume the same capture.
            if (!recording.IsRecording)
                return;
            bool submitVoiceQuestion = EndPttHold();
            byte[] wav = null;
            try
            {
                wav = recording.Finish();
            }
            catch (InvalidOperationException)
            {
                SetRecordingStatus("録音を取得できませんでした。");
            }
            finally
            {
                recordingElapsed.Stop();
                RefreshRecordingControls();
            }
            if (wav == null)
            {
                if (String.IsNullOrEmpty(status.Text) || status.Text.StartsWith("録音中", StringComparison.Ordinal))
                    SetRecordingStatus("録音データがありません。");
                actions.IsEnabled = !closing;
                UpdateDraftControls();
                return;
            }

            SubmitRecordedAudio(wav, submitVoiceQuestion);
        }

        private void SubmitRecordedAudio(byte[] wav, bool submitVoiceQuestion, bool handsFree = false)
        {
            PublicSession owner = session;
            TextBox draft = questionDraft;
            var cancellation = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            sttCancellation = cancellation;
            BeginOperation("文字起こし中です…", async () =>
            {
                bool submittingQuestion = false;
                try
                {
                    string text = cancellation.Task.IsCompleted
                        ? null : await client.TranscribeAsync(owner, wav, cancellation.Task);
                    if (closing || !ReferenceEquals(session, owner) || !ReferenceEquals(questionDraft, draft))
                        return;
                    if (handsFree)
                    {
                        if (cancellation.Task.IsCompleted || handsFreeSessionId != owner.Id)
                            return;
                        text = HandsFreeQuestion.FromTranscript(text);
                        if (text == null)
                            return;
                    }
                    if (!voiceInput || cancellation.Task.IsCompleted || String.IsNullOrWhiteSpace(text))
                    {
                        SetRecordingStatus("文字起こしを取り消しました。");
                        return;
                    }
                    if (!SessionClient.TextWithinLimit(text, 1000))
                    {
                        SetRecordingStatus("文字起こしが質問の上限を超えました。");
                        return;
                    }
                    if (submitVoiceQuestion)
                    {
                        SetStatus("返信を待っています…");
                        submittingQuestion = true;
                        await InvestigateWithPortraitAsync(owner, text, cancellation.Task, () =>
                        {
                            // The next step commits the verified proposal. Cancellation is available up to this point.
                            sttCancellation = null;
                            UpdateDraftControls();
                        });
                    }
                    else
                    {
                        draft.Text += (draft.Text.Length == 0 ? "" : Environment.NewLine) + text;
                        SetStatus("下書きに追記しました。内容を確認して送信できます。");
                    }
                }
                catch (SessionRejectedException error)
                {
                    if (submittingQuestion)
                        throw;
                    if (!closing)
                        SetStatus(error.Code == "stt_timeout"
                            ? "文字起こしがタイムアウトしました。テキストで調査を続けられます。"
                            : error.Code == "stt_unavailable" ? "文字起こしは利用できません。テキストで調査を続けられます。"
                            : "文字起こしを取得できませんでした。テキストで調査を続けられます。");
                }
                finally
                {
                    sttCancellation = null;
                }
            }, handsFree);
        }

        private void AddReturnAction()
        {
            AddAction("タイトルに戻る", "ReturnToTitle", () => BeginOperation("事件を終了しています…", async () =>
            {
                await client.SendAsync("close_game", session);
                SetSession(null);
                if (!closing)
                    ShowTitle();
            }), false);
        }

        private void ResetPage(string title, string automationId)
        {
            StopHandsFree();
            RemoveHistory();
            displayedInvestigation = null;
            pendingAutoRead = null;
            portraitView = null;
            questionDraft = null;
            sendQuestion = null;
            recordingControls = null;
            voiceInterruption = null;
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
            actions.Children.Add(CreateAction(label, automationId, action, primary));
        }

        private static Button CreateAction(string label, string automationId, Action action, bool primary)
        {
            var button = new Button
            {
                Content = label, FontSize = 18, MinHeight = 44, Padding = new Thickness(20, 8, 20, 8),
                Margin = new Thickness(0, 0, 12, 10), Background = primary ? AccentBrush : PanelBrush,
                Foreground = primary ? BackgroundBrush : TextBrush, BorderBrush = AccentBrush
            };
            AutomationProperties.SetAutomationId(button, automationId);
            button.Click += (sender, args) => action();
            return button;
        }

        private void SetSession(PublicSession snapshot)
        {
            session = snapshot;
            if (snapshot == null)
            {
                latestReplyView = null;
                evidenceView = null;
            }
            UpdatePortrait();
            UpdateDiagnostics();
        }

        private void UpdateDiagnostics()
        {
            if (diagnostics == null)
                return;
            string phase = session == null ? "TITLE" : session.Phase;
            string version = session == null ? "—" : session.Version.ToString();
            int turns = session == null ? 0 : session.TurnCount;
            string operation = closing ? "終了中" : activeOperation != null ? "処理中" : "待機";
            diagnostics.Text = String.Format("開発者診断  フェーズ {0}  状態版 {1}  確定ターン {2}  処理 {3}",
                phase, version, turns, operation);
        }

        private void SetStatus(string text)
        {
            status.Text = text;
            status.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        }

        private async Task<T> WithGenerationCancellation<T>(Func<Task, Action, Task<T>> operation)
        {
            var cancellation = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            generationCancellation = cancellation;
            cancelGeneration.IsEnabled = true;
            cancelGeneration.Visibility = Visibility.Visible;
            try { return await operation(cancellation.Task, () => { cancelGeneration.Visibility = Visibility.Collapsed; }); }
            finally
            {
                generationCancellation = null;
                cancelGeneration.Visibility = Visibility.Collapsed;
            }
        }

        private async void BeginOperation(string message, Func<Task> operation, bool keepHandsFree = false)
        {
            if (closing || activeOperation != null || (recording.IsRecording && !recording.IsHandsFree))
                return;
            if (!keepHandsFree)
                StopHandsFree();
            StopSpeech();
            actions.IsEnabled = false;
            SetStatus(message);
            activeOperation = PerformOperationAsync(operation);
            UpdateDiagnostics();
            UpdateDraftControls();
            if (historyView != null)
                historyView.SetBusy(true);
            try { await activeOperation; }
            finally
            {
                activeOperation = null;
                UpdateDiagnostics();
                if (!closing)
                    actions.IsEnabled = true;
                UpdateDraftControls();
                if (historyView != null)
                    historyView.SetBusy(closing);
                PublicSession next = pendingAutoRead;
                pendingAutoRead = null;
                if (audioSettings.AutoRead && next != null && ReferenceEquals(next, session)
                    && ReferenceEquals(next, displayedInvestigation) && historyView == null && !closing)
                    StartSpeech(next.TurnCount, automatic: true);
                else
                    TryListenHandsFree();
            }
        }

        private async Task PerformOperationAsync(Func<Task> operation)
        {
            // Let WPF render the preparation state before starting the process.
            await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.Background);
            if (closing)
                return;
            try
            {
                if (speechTask != null)
                    await speechTask;
                if (!closing)
                    await operation();
            }
            catch (SessionRejectedException error)
            {
                if (!closing)
                    SetStatus(error.Code == "scenario_invalid" ? "事件を開始できませんでした。もう一度お試しください。"
                        : error.Code == "conversation_unavailable" || error.Code == "reply_invalid"
                            ? "返信を受け取れませんでした。下書きを保持しています。"
                            : error.Code == "deduction_unavailable" || error.Code == "deduction_invalid"
                                ? "回答を解析できませんでした。入力内容を保持しています。"
                                : "操作を完了できませんでした。もう一度お試しください。");
            }
            catch (Exception)
            {
                ShowConnectionRestart();
            }
        }

        private void ShowConnectionRestart()
        {
            if (closing)
                return;
            StopSpeech();
            if (!StopHandsFree())
                CancelRecording();
            SetSession(null);
            ShowTitle();
            SetStatus("ゲームとの接続が切れました。ニューゲームからもう一度お試しください。");
        }

        private async void OnClosing(object sender, CancelEventArgs args)
        {
            if (readyToClose)
                return;
            args.Cancel = true;
            if (closing)
                return;

            closing = true;
            UpdatePortrait();
            StopSpeech();
            if (!StopHandsFree())
                CancelRecording();
            UpdateDiagnostics();
            if (generationCancellation != null)
                generationCancellation.TrySetResult(true);
            cancelGeneration.Visibility = Visibility.Collapsed;
            actions.IsEnabled = false;
            UpdateDraftControls();
            if (historyView != null)
                historyView.SetBusy(true);
            SetStatus("終了しています…");
            Stopwatch timer = Stopwatch.StartNew();
            await Task.Yield();
            try
            {
                while (recording.IsReleasing)
                    await Task.Delay(RecordingCapture.ReleaseIntervalMilliseconds);
                Task pending = activeOperation;
                if (speechTask != null)
                    pending = pending == null ? speechTask : Task.WhenAll(pending, speechTask);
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

        private sealed class HistoryView : DockPanel
        {
            private readonly StackPanel entries = new StackPanel { MaxWidth = 840 };
            private readonly ScrollViewer historyScroll;
            private readonly Button earlier;
            private readonly Button close;
            private readonly Button stop;
            private readonly Action<int> speakTurn;
            private readonly List<Button> playButtons = new List<Button>();
            internal int? BeforeTurn { get; private set; }

            internal HistoryView(HistoryPage page, Action loadEarlier, Action closeHistory,
                Action<int> speakTurn, Action stopSpeech)
            {
                this.speakTurn = speakTurn;
                Margin = new Thickness(28, 22, 28, 16);
                var header = new StackPanel { MaxWidth = 840 };
                var heading = Label("会話履歴", 34, AccentBrush);
                AutomationProperties.SetAutomationId(heading, "HistoryHeading");
                header.Children.Add(heading);

                var buttons = new WrapPanel { Margin = new Thickness(0, 12, 0, 0) };
                earlier = CreateAction("以前の会話を表示", "EarlierHistory", loadEarlier, false);
                close = CreateAction("閉じる", "CloseHistory", closeHistory, true);
                stop = CreateAction("読み上げを停止", "StopHistorySpeech", stopSpeech, false);
                stop.IsEnabled = false;
                buttons.Children.Add(earlier);
                buttons.Children.Add(stop);
                buttons.Children.Add(close);
                header.Children.Add(buttons);
                SetDock(header, Dock.Top);
                Children.Add(header);

                historyScroll = new ScrollViewer
                {
                    Content = entries, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                    HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled
                };
                AutomationProperties.SetAutomationId(historyScroll, "HistoryScroll");
                Children.Add(historyScroll);
                InsertPage(page);
                if (page.Entries.Count == 0)
                {
                    var empty = Label("会話履歴はありません", 18, TextBrush);
                    AutomationProperties.SetAutomationId(empty, "HistoryEmpty");
                    entries.Children.Add(empty);
                }
            }

            internal void ShowLatest()
            {
                historyScroll.ScrollToEnd();
            }

            internal void SetBusy(bool busy)
            {
                earlier.IsEnabled = !busy;
                close.IsEnabled = !busy;
                foreach (Button play in playButtons)
                    play.IsEnabled = !busy;
                if (!busy && !IsKeyboardFocusWithin)
                    close.Focus();
            }

            internal void SetSpeechActive(bool active)
            {
                stop.IsEnabled = active;
            }

            internal void AddEarlier(HistoryPage page)
            {
                InsertPage(page);
                historyScroll.ScrollToTop();
            }

            private void InsertPage(HistoryPage page)
            {
                // The client has verified the exact contiguous range before it reaches the view.
                for (int index = 0; index < page.Entries.Count; index++)
                {
                    HistoryEntry entry = page.Entries[index];
                    var pair = new StackPanel();
                    var turn = Label(entry.Turn + " ターン", 16, AccentBrush);
                    AutomationProperties.SetAutomationId(turn, "HistoryTurn");
                    pair.Children.Add(turn);
                    pair.Children.Add(HistoryText("質問", entry.Question, "HistoryQuestion"));
                    pair.Children.Add(HistoryText("返信", entry.Reply, "HistoryReply"));
                    var play = CreateAction("読み上げ", "SpeakHistoryTurn" + entry.Turn, () => speakTurn(entry.Turn), false);
                    AutomationProperties.SetName(play, entry.Turn + " ターンの返信を読み上げ");
                    play.HorizontalAlignment = HorizontalAlignment.Left;
                    playButtons.Add(play);
                    pair.Children.Add(play);
                    entries.Children.Insert(index, new Border
                    {
                        Background = PanelBrush, CornerRadius = new CornerRadius(5),
                        Padding = new Thickness(16), Margin = new Thickness(0, 0, 0, 10), Child = pair
                    });
                }
                BeforeTurn = page.NextBeforeTurn;
                earlier.Visibility = BeforeTurn.HasValue ? Visibility.Visible : Visibility.Collapsed;
            }

            private static StackPanel HistoryText(string heading, string value, string automationId)
            {
                var block = new StackPanel { Margin = new Thickness(0, 8, 0, 0) };
                block.Children.Add(Label(heading, 16, AccentBrush));
                var body = Label(value, 18, TextBrush);
                AutomationProperties.SetAutomationId(body, automationId);
                block.Children.Add(body);
                return block;
            }
        }
    }
}
