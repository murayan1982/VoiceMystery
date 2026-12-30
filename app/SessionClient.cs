using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Xml;
using System.Xml.Linq;

namespace VoiceMystery
{
    internal sealed class PublicClue
    {
        internal readonly string Title;
        internal readonly string Evidence;

        internal PublicClue(string title, string evidence)
        {
            Title = title;
            Evidence = evidence;
        }
    }

    internal sealed class PublicCharacter
    {
        internal readonly string Id;
        internal readonly string Name;
        internal readonly string Role;
        internal readonly string PortraitAssetId;

        internal PublicCharacter(string id, string name, string role, string portraitAssetId)
        {
            Id = id;
            Name = name;
            Role = role;
            PortraitAssetId = portraitAssetId;
        }
    }

    internal sealed class PublicSession
    {
        internal readonly string Id;
        internal readonly string ScenarioId;
        internal readonly int Version;
        internal readonly int TurnCount;
        internal readonly string Phase;
        internal readonly string Title;
        internal readonly string Overview;
        internal readonly string Location;
        internal readonly string BackgroundAssetId;
        internal readonly string ExpressionId;
        internal readonly PublicCharacter Character;
        internal readonly IList<PublicClue> Clues;

        internal PublicSession(string id, int version, int turnCount, string phase, string title, string overview,
            string location, string backgroundAssetId, string expressionId, PublicCharacter character, IList<PublicClue> clues,
            string scenarioId = null)
        {
            Id = id;
            ScenarioId = scenarioId;
            Version = version;
            TurnCount = turnCount;
            Phase = phase;
            Title = title;
            Overview = overview;
            Location = location;
            BackgroundAssetId = backgroundAssetId;
            ExpressionId = expressionId;
            Character = character;
            Clues = clues;
        }

        internal bool IsNextInvestigationTurn(PublicSession previous)
        {
            return previous != null && Id == previous.Id
                && previous.Phase == "INVESTIGATING" && Phase == "INVESTIGATING"
                && Version == previous.Version + 1 && TurnCount == previous.TurnCount + 1;
        }
    }

    internal sealed class HistoryEntry
    {
        internal readonly int Turn;
        internal readonly string Question;
        internal readonly string Reply;

        internal HistoryEntry(int turn, string question, string reply)
        {
            Turn = turn;
            Question = question;
            Reply = reply;
        }
    }

    internal sealed class HistoryPage
    {
        internal readonly IList<HistoryEntry> Entries;
        internal readonly int? NextBeforeTurn;

        internal HistoryPage(IList<HistoryEntry> entries, int? nextBeforeTurn)
        {
            Entries = entries;
            NextBeforeTurn = nextBeforeTurn;
        }
    }

    internal sealed class SessionRejectedException : Exception
    {
        internal readonly string Code;

        internal SessionRejectedException(string code) : base("Session request rejected.")
        {
            Code = code;
        }
    }

    internal sealed class EndingEvidence
    {
        internal readonly string Title, Text;
        internal readonly bool Acquired;

        internal EndingEvidence(string title, string text, bool acquired)
        {
            Title = title;
            Text = text;
            Acquired = acquired;
        }
    }

    internal sealed class EndingItem
    {
        internal readonly bool Correct;
        internal readonly string TruthLabel;
        internal readonly IList<EndingEvidence> Evidence;

        internal EndingItem(bool correct, string truthLabel, IList<EndingEvidence> evidence)
        {
            Correct = correct;
            TruthLabel = truthLabel;
            Evidence = evidence;
        }
    }

    internal sealed class EndingDetails
    {
        internal readonly string Title, Text, TruthSummary;
        internal readonly IList<EndingItem> Items;
        internal readonly IList<EndingEvidence> Missing;

        internal EndingDetails(string title, string text, string truthSummary,
            IList<EndingItem> items, IList<EndingEvidence> missing)
        {
            Title = title;
            Text = text;
            TruthSummary = truthSummary;
            Items = items;
            Missing = missing;
        }
    }

    internal sealed class VoiceProviderStatus
    {
        internal readonly string Provider;
        internal readonly string Settings;
        internal readonly string Availability;

        internal VoiceProviderStatus(string provider, string settings, string availability)
        {
            Provider = provider;
            Settings = settings;
            Availability = availability;
        }
    }

    internal sealed class VoiceStatus
    {
        internal readonly VoiceProviderStatus Stt;
        internal readonly VoiceProviderStatus Tts;

        internal VoiceStatus(VoiceProviderStatus stt, VoiceProviderStatus tts)
        {
            Stt = stt;
            Tts = tts;
        }
    }

    internal sealed class PlaybackAudio
    {
        internal readonly byte[] Data;
        internal readonly bool IsMp3;

        internal PlaybackAudio(byte[] data, bool isMp3)
        {
            Data = data;
            IsMp3 = isMp3;
        }
    }

    internal sealed class SessionResponse
    {
        internal readonly PublicSession State;
        internal readonly string ReplyText;
        internal readonly HistoryPage History;
        internal readonly string ProposalId;
        internal readonly string[] Interpretation;
        internal readonly int? Score;
        internal readonly EndingDetails Ending;
        internal readonly PlaybackAudio Audio;
        internal readonly VoiceStatus Voice;
        internal readonly bool IsNewTurn;

        internal SessionResponse(PublicSession state, string replyText, HistoryPage history = null,
            string proposalId = null, string[] interpretation = null, int? score = null, EndingDetails ending = null,
            PlaybackAudio audio = null, VoiceStatus voice = null, bool isNewTurn = false)
        {
            State = state;
            ReplyText = replyText;
            History = history;
            ProposalId = proposalId;
            Interpretation = interpretation;
            Score = score;
            Ending = ending;
            Audio = audio;
            Voice = voice;
            IsNewTurn = isNewTurn;
        }
    }

    internal sealed class SessionConnectionException : Exception
    {
        internal SessionConnectionException() : base("Session connection failed.") { }
    }

    // The window serializes operations. The transport also accepts cancellation while generation is pending.
    internal sealed class SessionClient
    {
        private const int RequestTimeout = 5000;
        internal const int StartTimeout = 120000;
        private const int StartDrainTimeout = 30000;
        private const string FallbackText = "シナリオの生成に失敗したため、固定事件に切り替えます。";
        private static readonly string[] DeductionKeys = { "actor", "method", "motive", "location" };
        internal const int DeductionAnswerLimit = 1000;
        private const int HistoryPageSize = 20;
        private const int CommittedReplyLimit = 5008;
        private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
        private static readonly HashSet<string> ErrorCodes = new HashSet<string>(StringComparer.Ordinal)
        {
            "invalid_request", "unsupported_protocol", "unknown_command", "scenario_invalid",
            "session_mismatch", "state_conflict", "invalid_phase", "internal_error",
            "proposal_pending", "proposal_mismatch", "request_conflict", "cancelled", "generation_busy"
        };

        internal static readonly string RepositoryRoot = Path.GetFullPath(
            Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", ".."));
        private Transport transport;
        private Task stopping;
        private string lastSessionId;
        private bool starting;
        internal event Action ConnectionLost;

        internal async Task<PublicSession> SendAsync(string command, PublicSession current)
        {
            return (await SendRequestAsync(command, current, null)).State;
        }

        internal async Task<SessionResponse> InvestigateAsync(PublicSession current, string text,
            Task cancellation, Action generationEnded)
        {
            SessionResponse proposal = await GenerateAsync("investigate", current,
                new Dictionary<string, object> { { "text", text } }, cancellation, generationEnded);
            if (proposal == null)
                return null;
            return await SendRequestAsync("commit_turn", current,
                new Dictionary<string, object> { { "proposal_id", proposal.ProposalId } }, text);
        }

        internal async Task<string> TranscribeAsync(PublicSession current, byte[] wav, Task cancellation)
        {
            SessionResponse result = await GenerateAsync("transcribe", current,
                new Dictionary<string, object> { { "wav_base64", Convert.ToBase64String(wav) } },
                cancellation, () => { });
            return result == null ? null : result.ReplyText;
        }

        internal async Task<PlaybackAudio> SynthesizeAsync(PublicSession current, int turn, Task cancellation)
        {
            SessionResponse result = await GenerateAsync("synthesize", current,
                new Dictionary<string, object> { { "turn", turn } }, cancellation, () => { });
            return result == null ? null : result.Audio;
        }

        internal async Task<VoiceStatus> GetVoiceStatusAsync()
        {
            return (await SendRequestAsync("voice_status", null, null)).Voice;
        }

        internal async Task<HistoryPage> GetHistoryAsync(PublicSession current, int? beforeTurn)
        {
            var payload = new Dictionary<string, object> { { "before_turn", beforeTurn } };
            return (await SendRequestAsync("get_history", current, payload)).History;
        }

        internal Task<SessionResponse> EvaluateDeductionAsync(PublicSession current, string[] answers,
            Task cancellation, Action generationEnded)
        {
            var payload = new Dictionary<string, object>();
            for (int i = 0; i < DeductionKeys.Length; i++)
                payload.Add(DeductionKeys[i], answers[i] ?? "");
            return GenerateAsync("evaluate_deduction", current, payload, cancellation, generationEnded);
        }

        internal Task<SessionResponse> ResolveDeductionAsync(PublicSession current, string proposalId, bool commit)
        {
            return SendRequestAsync(commit ? "commit_deduction" : "cancel_deduction", current,
                new Dictionary<string, object> { { "proposal_id", proposalId } });
        }

        internal async Task<string> GetHintAsync(PublicSession current)
        {
            return (await SendRequestAsync("get_hint", current, null)).ReplyText;
        }

        private static bool IsStart(string command)
        {
            return command == "new_game" || command == "new_generated_game" || command == "load_generated_game";
        }

        internal async Task<PublicSession> StartGameAsync(Dictionary<string, string> conditions, string caseId,
            Task cancellation, Func<string, Task<bool>> displayFallback)
        {
            if (starting)
                throw new SessionRejectedException("generation_busy");
            starting = true;
            try
            {
                return await RunStartAsync(conditions, caseId, cancellation, displayFallback);
            }
            finally
            {
                starting = false;
            }
        }

        private async Task<PublicSession> RunStartAsync(Dictionary<string, string> conditions, string caseId,
            Task cancellation, Func<string, Task<bool>> displayFallback)
        {
            try
            {
                if (stopping != null)
                {
                    await stopping;
                    stopping = null;
                }
                if (transport == null)
                    StartProcess();
                string command = caseId == null ? "new_generated_game" : "load_generated_game";
                var payload = new Dictionary<string, object>();
                if (caseId == null)
                    payload.Add("conditions", conditions);
                else
                    payload.Add("case_id", caseId);
                string id = Guid.NewGuid().ToString();
                var notice = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
                bool acknowledged = false;
                Transport channel = transport;
                var pending = ExchangeAsync(channel, command, null, StartTimeout + StartDrainTimeout, payload, id,
                    caseId == null ? notice : null);
                try
                {
                    using (var timer = new CancellationTokenSource())
                    {
                        var deadline = Task.Delay(StartTimeout, timer.Token);
                        var ready = await Task.WhenAny(pending, cancellation, deadline, notice.Task);
                        if (ready == notice.Task && !cancellation.IsCompleted && !deadline.IsCompleted)
                        {
                            bool displayed = await displayFallback(await notice.Task);
                            if (!cancellation.IsCompleted && !deadline.IsCompleted)
                            {
                                await ExchangeAsync(channel, "acknowledge_fallback", null, RequestTimeout,
                                    new Dictionary<string, object> { { "target_request_id", id }, { "displayed", displayed } });
                                acknowledged = displayed;
                                ready = await Task.WhenAny(pending, cancellation, deadline);
                            }
                        }
                        if (ready != pending && !pending.IsCompleted)
                        {
                            // A receipt is not the terminal result. A completed start can win this race.
                            try
                            {
                                await ExchangeAsync(channel, "cancel_game_start", null, RequestTimeout,
                                    new Dictionary<string, object> { { "target_request_id", id } });
                            }
                            catch (SessionRejectedException error)
                            {
                                if (error.Code != "request_conflict")
                                    throw new SessionConnectionException();
                            }
                            if (await Task.WhenAny(pending, Task.Delay(StartDrainTimeout)) != pending)
                                throw new SessionConnectionException();
                        }
                        timer.Cancel();
                    }
                    var state = (await pending).State;
                    Require(state.Id != lastSessionId);
                    Require(caseId == null ? (state.ScenarioId == "CASE-001") == notice.Task.IsCompleted
                        && (!notice.Task.IsCompleted || acknowledged) : state.ScenarioId == caseId);
                    lastSessionId = state.Id;
                    return state;
                }
                finally
                {
                    ObserveFault(pending);
                }
            }
            catch (SessionRejectedException)
            {
                throw;
            }
            catch (Exception)
            {
                // An unconfirmed start must not share a connection with the next session.
            }
            await AbortAsync();
            throw new SessionConnectionException();
        }

        private async Task<SessionResponse> GenerateAsync(string command, PublicSession current,
            Dictionary<string, object> payload, Task cancellation, Action generationEnded)
        {
            try
            {
                string requestId = Guid.NewGuid().ToString();
                bool voice = command == "transcribe" || command == "synthesize";
                int timeout = voice ? 50000 : RequestTimeout;
                Task<SessionResponse> pending = ExchangeAsync(transport, command, current, timeout, payload, requestId);
                try
                {
                    if (await Task.WhenAny(pending, cancellation) == pending && !cancellation.IsCompleted)
                    {
                        SessionResponse completed = await pending;
                        generationEnded();
                        return completed;
                    }

                    bool cancelled = false;
                    try
                    {
                        await ExchangeAsync(transport, "cancel_generation", current, RequestTimeout,
                            new Dictionary<string, object> { { "target_request_id", requestId } });
                        cancelled = true;
                    }
                    catch (SessionRejectedException error)
                    {
                        if (error.Code != "proposal_mismatch" && error.Code != "state_conflict")
                            throw new SessionConnectionException();
                    }

                    SessionResponse candidate = await pending;
                    if (voice)
                        return null;
                    Require(!cancelled);
                    var proposal = new Dictionary<string, object> { { "proposal_id", candidate.ProposalId } };
                    if (command == "investigate")
                    {
                        await ExchangeAsync(transport, "cancel_turn", current, RequestTimeout, proposal);
                        return null;
                    }
                    return await ExchangeAsync(transport, "cancel_deduction", candidate.State, RequestTimeout, proposal);
                }
                catch (SessionRejectedException error)
                {
                    if (error.Code == "cancelled" && cancellation.IsCompleted)
                        return null;
                    throw;
                }
                finally
                {
                    ObserveFault(pending);
                }
            }
            catch (SessionRejectedException)
            {
                throw;
            }
            catch (Exception)
            {
                // An uncertain generation or exchange cannot be reused.
            }
            await AbortAsync();
            throw new SessionConnectionException();
        }

        private async Task<SessionResponse> SendRequestAsync(string command, PublicSession current,
            Dictionary<string, object> payload, string question = null)
        {
            try
            {
                if (stopping != null)
                {
                    await stopping;
                    stopping = null;
                }
                if (transport == null && (command == "new_game" || command == "voice_status"))
                    StartProcess();
                Require(transport != null);
                SessionResponse response = command == "commit_turn" || command == "commit_deduction"
                    ? await CommitAsync(transport, command, current, payload, question)
                    : await ExchangeAsync(transport, command, current, RequestTimeout, payload);
                if (command == "new_game")
                {
                    Require(response.State.Id != lastSessionId);
                    lastSessionId = response.State.Id;
                }
                return response;
            }
            catch (SessionRejectedException)
            {
                throw;
            }
            catch (Exception)
            {
                // An uncertain generation or exchange cannot be reused.
            }
            await AbortAsync();
            throw new SessionConnectionException();
        }

        private static void ObserveFault(Task work)
        {
            work.ContinueWith(failed => GC.KeepAlive(failed.Exception), TaskContinuationOptions.OnlyOnFaulted);
        }

        private static async Task<SessionResponse> CommitAsync(Transport channel, string command, PublicSession current,
            Dictionary<string, object> proposal, string question)
        {
            string requestId = Guid.NewGuid().ToString();
            bool retried = false;
            try
            {
                SessionResponse committed = await ExchangeAsync(channel, command, current, RequestTimeout,
                    proposal, requestId, onRetry: () => retried = true);
                return command == "commit_turn" && !retried
                    ? new SessionResponse(committed.State, committed.ReplyText, isNewTurn: true)
                    : committed;
            }
            catch (TimeoutException) { }
            catch (SessionRejectedException)
            {
                if (!retried)
                    throw;
            }

            SessionResponse latest;
            try
            {
                latest = await ReadRecoveryStateAsync(channel, current);
                if (latest.State.Version == current.Version)
                {
                    // A confirmed unchanged state permits discarding the still pending candidate.
                    bool turn = command == "commit_turn";
                    try
                    {
                        SessionResponse cancelled = await ExchangeAsync(channel,
                            turn ? "cancel_turn" : "cancel_deduction", current, RequestTimeout, proposal);
                        return turn ? new SessionResponse(latest.State, null) : cancelled;
                    }
                    catch (SessionRejectedException error)
                    {
                        if (error.Code == "proposal_mismatch" && turn)
                            return new SessionResponse(latest.State, null);
                        throw;
                    }
                }
                Require(latest.State.Version > current.Version);
                Require(command == "commit_turn"
                    ? latest.State.IsNextInvestigationTurn(current)
                    : latest.State.Phase == "RESULT" && latest.Ending != null);
                if (command == "commit_turn")
                    await VerifyConfirmedReplyAsync(channel, latest, question);
                return latest;
            }
            catch (SessionRejectedException)
            {
                throw new SessionConnectionException();
            }
        }

        internal async Task<SessionResponse> RecoverInvestigationAsync(SessionResponse confirmed, string question)
        {
            Transport channel = transport;
            SessionResponse recovered = await ReadRecoveryStateAsync(channel, confirmed.State);
            Require(recovered.State.Phase == "INVESTIGATING"
                && recovered.State.Version == confirmed.State.Version
                && recovered.State.TurnCount == confirmed.State.TurnCount
                && recovered.ReplyText == confirmed.ReplyText);
            await VerifyConfirmedReplyAsync(channel, recovered, question);
            return recovered;
        }

        private static Task<SessionResponse> ReadRecoveryStateAsync(Transport channel, PublicSession current)
        {
            return ExchangeAsync(channel, "get_state", current, RequestTimeout,
                new Dictionary<string, object> { { "recover", true } });
        }

        private static async Task VerifyConfirmedReplyAsync(Transport channel, SessionResponse confirmed, string question)
        {
            SessionResponse history = await ExchangeAsync(channel, "get_history", confirmed.State, RequestTimeout,
                new Dictionary<string, object> { { "before_turn", null } });
            IList<HistoryEntry> entries = history.History.Entries;
            Require(entries.Count > 0);
            HistoryEntry latest = entries[entries.Count - 1];
            Require(latest.Turn == confirmed.State.TurnCount && latest.Question == question
                && latest.Reply == confirmed.ReplyText);
        }

        internal async Task ShutdownAsync(int milliseconds)
        {
            Transport channel = transport;
            if (channel == null || milliseconds <= 0)
            {
                await AbortAsync();
                return;
            }

            Stopwatch timer = Stopwatch.StartNew();
            try
            {
                await ExchangeAsync(channel, "shutdown", null, milliseconds);
                int remaining = Math.Max(0, milliseconds - (int)timer.ElapsedMilliseconds);
                await Task.Run(() => channel.Child.WaitForExit(remaining));
            }
            catch (Exception)
            {
                // A failed shutdown exchange still leads to process reclamation.
            }
            await AbortAsync();
        }

        internal Task AbortAsync()
        {
            if (transport == null)
                return stopping ?? Task.FromResult(false);
            Transport channel = transport;
            transport = null;
            channel.Fail();
            stopping = Task.Run(() =>
            {
                using (Process child = channel.Child)
                {
                    if (!child.HasExited)
                    {
                        try { child.Kill(); }
                        catch (InvalidOperationException) { }
                        catch (System.ComponentModel.Win32Exception)
                        {
                            if (!child.HasExited)
                                throw;
                        }
                    }
                    child.WaitForExit();
                }
            });
            return stopping;
        }

        private void StartProcess()
        {
            string python = Path.Combine(RepositoryRoot, ".venv", "Scripts", "python.exe");
            string bridge = Path.Combine(RepositoryRoot, "bridge", "session_ipc.py");
            Require(File.Exists(python) && File.Exists(bridge));
            var start = new ProcessStartInfo(python, "-I -B -u \"" + bridge + "\"")
            {
                WorkingDirectory = RepositoryRoot,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Utf8,
                StandardErrorEncoding = Encoding.UTF8
            };
            Process child = Process.Start(start);
            Require(child != null);
            transport = new Transport(child);
            child.ErrorDataReceived += (sender, args) => { };
            child.BeginErrorReadLine();
            ObserveFault(WatchConnectionAsync(transport));
        }

        private async Task WatchConnectionAsync(Transport channel)
        {
            await channel.Disconnected;
            if (!ReferenceEquals(transport, channel))
                return; // Intentional shutdown or a superseded worker.
            ObserveFault(AbortAsync());
            var handler = ConnectionLost;
            if (handler != null)
                handler();
        }

        private static async Task<SessionResponse> ExchangeAsync(Transport channel, string command,
            PublicSession current, int milliseconds, Dictionary<string, object> payload = null, string requestId = null,
            TaskCompletionSource<string> notice = null, Action onRetry = null)
        {
            Require(channel != null);
            requestId = requestId ?? Guid.NewGuid().ToString();
            byte[] bytes = SerializeRequest(command, current, payload, requestId);
            Require(onRetry == null || command == "commit_turn" || command == "commit_deduction");
            XElement root = await channel.ExchangeAsync(requestId, bytes, milliseconds, notice, onRetry);
            int? beforeTurn = command == "get_history" ? (int?)payload["before_turn"] : null;
            return ReadResponse(root, requestId, command, current, beforeTurn,
                command == "get_state" && payload != null,
                command == "synthesize" ? (int?)payload["turn"] : null);
        }

        internal static byte[] SerializeRequest(string command, PublicSession current,
            Dictionary<string, object> payload, string requestId)
        {
            var request = new Dictionary<string, object>
            {
                { "protocol_version", 1 }, { "request_id", requestId },
                { "session_id", current == null ? null : current.Id },
                { "expected_state_version", current == null || command == "get_state" ? (int?)null : current.Version },
                { "command", command }, { "payload", payload ?? new Dictionary<string, object>() }
            };
            return Utf8.GetBytes(new JavaScriptSerializer().Serialize(request) + "\n");
        }

        internal static void ReceiveFallback(XElement root, string id, TaskCompletionSource<string> notice)
        {
            Require(notice != null && notice.TrySetResult(ReadFallback(root, id)));
        }

        private static string ReadFallback(XElement root, string id)
        {
            var outer = Object(root, "protocol_version", "request_id", "session_id", "status", "state_version", "payload");
            Require(Number(outer["protocol_version"]) == 1 && Text(outer["request_id"]) == id
                && Text(outer["status"]) == "fallback" && IsType(outer["session_id"], "null")
                && IsType(outer["state_version"], "null"));
            var payload = Object(outer["payload"], "code", "text");
            Require(Text(payload["code"]) == "scenario_generation_fallback" && Text(payload["text"]) == FallbackText);
            return FallbackText;
        }

        internal sealed class CommitReplay
        {
            internal readonly string Id;
            private XElement first;
            private bool matched;

            internal CommitReplay(string id)
            {
                Id = id;
            }

            // Only the first response completes the request. The second must repeat it in full.
            internal bool IsDuplicate(XElement response)
            {
                if (first == null)
                {
                    first = response;
                    return false;
                }
                Require(!matched && XNode.DeepEquals(first, response));
                matched = true;
                return true;
            }
        }

        private sealed class Transport
        {
            internal readonly Process Child;
            private readonly object gate = new object();
            private readonly SemaphoreSlim writer = new SemaphoreSlim(1);
            private readonly Dictionary<string, TaskCompletionSource<XElement>> pending =
                new Dictionary<string, TaskCompletionSource<XElement>>(StringComparer.Ordinal);
            private readonly Dictionary<string, TaskCompletionSource<string>> notices =
                new Dictionary<string, TaskCompletionSource<string>>(StringComparer.Ordinal);
            // The window serializes commits. Keep the most recent retry until the next
            // retry, including the interval after its caller has consumed the first reply.
            private CommitReplay retry;
            private bool failed;
            private readonly TaskCompletionSource<bool> disconnected = new TaskCompletionSource<bool>(
                TaskCreationOptions.RunContinuationsAsynchronously);
            internal Task Disconnected { get { return disconnected.Task; } }

            internal Transport(Process child)
            {
                Child = child;
                Task.Run((Action)ReadResponses);
            }

            internal async Task<XElement> ExchangeAsync(string id, byte[] bytes, int milliseconds,
                TaskCompletionSource<string> notice, Action onRetry)
            {
                var response = new TaskCompletionSource<XElement>(TaskCreationOptions.RunContinuationsAsynchronously);
                lock (gate)
                {
                    Require(!failed);
                    pending.Add(id, response);
                    if (notice != null)
                        notices.Add(id, notice);
                }
                try
                {
                    ObserveFault(WriteRequestAsync(bytes));
                    while (!await WaitForResponseAsync(response.Task, milliseconds))
                    {
                        lock (gate)
                        {
                            if (response.Task.IsCompleted)
                                break;
                            if (onRetry == null)
                                throw new TimeoutException();
                            // Keep the same pending entry across both sends. No reply can
                            // fall between removal of the first waiter and registration of a second.
                            retry = new CommitReplay(id);
                            onRetry();
                            onRetry = null;
                        }
                        ObserveFault(WriteRequestAsync(bytes));
                    }
                    return await response.Task;
                }
                finally
                {
                    lock (gate)
                    {
                        notices.Remove(id);
                        pending.Remove(id);
                    }
                    if (response.Task.IsFaulted)
                        GC.KeepAlive(response.Task.Exception);
                }
            }

            private static async Task<bool> WaitForResponseAsync(Task response, int milliseconds)
            {
                using (var timeout = new CancellationTokenSource())
                {
                    bool ready = await Task.WhenAny(response, Task.Delay(milliseconds, timeout.Token)) == response;
                    timeout.Cancel();
                    return ready;
                }
            }

            private async Task WriteRequestAsync(byte[] bytes)
            {
                await writer.WaitAsync().ConfigureAwait(false);
                try
                {
                    Stream input = Child.StandardInput.BaseStream;
                    await input.WriteAsync(bytes, 0, bytes.Length).ConfigureAwait(false);
                    await input.FlushAsync().ConfigureAwait(false);
                }
                catch (Exception)
                {
                    Fail();
                }
                finally
                {
                    writer.Release();
                }
            }

            private void ReadResponses()
            {
                try
                {
                    string line;
                    while ((line = Child.StandardOutput.ReadLine()) != null)
                    {
                        XElement root;
                        using (XmlDictionaryReader reader = JsonReaderWriterFactory.CreateJsonReader(
                            Utf8.GetBytes(line), XmlDictionaryReaderQuotas.Max))
                            root = XElement.Load(reader, LoadOptions.PreserveWhitespace);
                        var outer = Object(root, "protocol_version", "request_id", "session_id",
                            "status", "state_version", "payload");
                        Require(Number(outer["protocol_version"]) == 1);
                        string id = Text(outer["request_id"]);
                        lock (gate)
                        {
                            TaskCompletionSource<XElement> response;
                            if (Text(outer["status"]) == "fallback")
                            {
                                TaskCompletionSource<string> notice;
                                Require(notices.TryGetValue(id, out notice) && !pending[id].Task.IsCompleted);
                                ReceiveFallback(root, id, notice);
                            }
                            else if (retry != null && retry.Id == id && retry.IsDuplicate(root))
                            {
                                continue;
                            }
                            else if (pending.TryGetValue(id, out response))
                                Require(response.TrySetResult(root));
                        }
                    }
                }
                catch (Exception)
                {
                    // Malformed output leaves any outstanding exchange untrustworthy.
                }
                finally
                {
                    Fail();
                }
            }

            internal void Fail()
            {
                lock (gate)
                {
                    failed = true;
                    foreach (var response in pending.Values)
                        response.TrySetException(new SessionConnectionException());
                }
                disconnected.TrySetResult(true);
            }
        }

        internal static SessionResponse ReadResponse(XElement root, string requestId, string command,
            PublicSession current, int? beforeTurn, bool recovery, int? speechTurn)
        {
            Dictionary<string, XElement> outer = Object(root, "protocol_version", "request_id", "session_id",
                "status", "state_version", "payload");
            Require(Number(outer["protocol_version"]) == 1 && Text(outer["request_id"]) == requestId);

            string status = Text(outer["status"]);
            XElement payload = outer["payload"];
            if (status == "error")
            {
                Require(IsType(outer["session_id"], "null") && IsType(outer["state_version"], "null"));
                string code = Text(Object(payload, "code")["code"]);
                Require(ErrorCodes.Contains(code)
                    || (command == "new_generated_game" && code == "generation_disabled")
                    || (command == "new_generated_game" && code == "fallback_notification_failed")
                    || (command == "load_generated_game" && code == "stored_scenario_invalid")
                    || (command == "investigate"
                    && (code == "conversation_unavailable" || code == "reply_invalid"))
                    || (command == "evaluate_deduction" && (code == "deduction_unavailable" || code == "deduction_invalid"))
                    || (command == "transcribe" && (code == "invalid_audio" || code == "stt_unavailable"
                        || code == "stt_failed" || code == "stt_timeout"))
                    || (command == "synthesize" && (code == "tts_unavailable" || code == "tts_failed"
                        || code == "tts_timeout")));
                throw new SessionRejectedException(code);
            }
            if (command == "investigate")
            {
                Require(status == "proposed" && current != null && current.Phase == "INVESTIGATING"
                    && Text(outer["session_id"]) == current.Id && Number(outer["state_version"]) == current.Version);
                string proposalId = Text(Object(payload, "proposal_id")["proposal_id"]);
                Guid proposalGuid;
                Require(Guid.TryParseExact(proposalId, "D", out proposalGuid) && proposalId[14] == '4');
                return new SessionResponse(null, null, proposalId: proposalId);
            }
            Require(status == "ok");
            if (command == "voice_status")
            {
                Require(IsType(outer["session_id"], "null") && IsType(outer["state_version"], "null"));
                var voice = Object(payload, "stt", "tts");
                return new SessionResponse(null, null, voice: new VoiceStatus(
                    ReadVoiceProvider(voice["stt"], "openai"), ReadVoiceProvider(voice["tts"], "elevenlabs")));
            }
            if (command == "get_hint")
            {
                Require(current != null && current.Phase == "INVESTIGATING"
                    && Text(outer["session_id"]) == current.Id && Number(outer["state_version"]) == current.Version);
                var hint = Object(payload, "kind", "text");
                string kind = Text(hint["kind"]);
                string text = Text(hint["text"]);
                Require((kind == "specific" || kind == "general") && !String.IsNullOrWhiteSpace(text)
                    && TextWithinLimit(text, 256) && !Array.Exists(text.ToCharArray(), Char.IsControl));
                return new SessionResponse(null, text);
            }
            if (command == "shutdown" || command == "cancel_game_start" || command == "acknowledge_fallback")
            {
                Require(IsType(outer["session_id"], "null") && IsType(outer["state_version"], "null"));
                Object(payload);
                return null;
            }
            if (command == "cancel_generation" || command == "cancel_turn")
            {
                Require(current != null && Text(outer["session_id"]) == current.Id
                    && Number(outer["state_version"]) == current.Version);
                Object(payload);
                return null;
            }
            if (command == "synthesize")
            {
                Require(current != null && current.Phase == "INVESTIGATING"
                    && Text(outer["session_id"]) == current.Id && Number(outer["state_version"]) == current.Version);
                bool isMp3 = payload.Element("mp3_base64") != null;
                string field = isMp3 ? "mp3_base64" : "wav_base64";
                var audioPayload = Object(payload, "turn", field);
                Require(speechTurn.HasValue && speechTurn.Value > 0 && speechTurn.Value <= current.TurnCount
                    && Number(audioPayload["turn"]) == speechTurn.Value);
                const int maxAudioBytes = 30 * 16000 * 2 + 4096;
                string encoded = Text(audioPayload[field]);
                Require(encoded.Length <= 4 * ((maxAudioBytes + 2) / 3));
                byte[] audio = Convert.FromBase64String(encoded);
                Require(audio.Length <= maxAudioBytes && audio.Length >= (isMp3 ? 10 : 44));
                if (isMp3)
                    Require((audio[0] == 'I' && audio[1] == 'D' && audio[2] == '3')
                        || (audio[0] == 0xff && (audio[1] & 0xe0) == 0xe0));
                return new SessionResponse(null, null, audio: new PlaybackAudio(audio, isMp3));
            }
            if (command == "transcribe")
            {
                Require(current != null && current.Phase == "INVESTIGATING"
                    && Text(outer["session_id"]) == current.Id && Number(outer["state_version"]) == current.Version);
                string transcript = Text(Object(payload, "transcript")["transcript"]);
                Require(!String.IsNullOrWhiteSpace(transcript) && TextWithinLimit(transcript, 1000));
                return new SessionResponse(null, transcript);
            }
            if (command == "get_history")
            {
                Require(current != null && current.Phase == "INVESTIGATING"
                    && Text(outer["session_id"]) == current.Id && Number(outer["state_version"]) == current.Version);
                return new SessionResponse(null, null, ReadHistoryPage(payload, current.TurnCount, beforeTurn));
            }

            string deductionProposal = null;
            string[] interpretation = null;
            int? score = null;
            EndingDetails ending = null;
            string replyText = null;
            bool recoveredResult = false;
            if (recovery)
            {
                var recoveredState = payload.Element("state");
                Require(recoveredState != null);
                var phaseElement = recoveredState.Element("phase");
                Require(phaseElement != null);
                string recoveredPhase = Text(phaseElement);
                if (recoveredPhase == "INVESTIGATING")
                {
                    var investigation = Object(payload, "state", "reply_text");
                    if (!IsType(investigation["reply_text"], "null"))
                    {
                        replyText = Text(investigation["reply_text"]);
                        Require(!String.IsNullOrWhiteSpace(replyText) && TextWithinLimit(replyText, CommittedReplyLimit));
                    }
                    payload = investigation["state"];
                }
                else if (recoveredPhase == "RESULT")
                    recoveredResult = true;
                else
                    payload = Object(payload, "state")["state"];
            }
            if (command == "evaluate_deduction")
            {
                var evaluation = Object(payload, "state", "proposal_id", "interpretation");
                deductionProposal = Text(evaluation["proposal_id"]);
                Guid proposalGuid;
                Require(Guid.TryParseExact(deductionProposal, "D", out proposalGuid) && deductionProposal[14] == '4');
                var labels = Object(evaluation["interpretation"], DeductionKeys);
                interpretation = new string[DeductionKeys.Length];
                for (int i = 0; i < DeductionKeys.Length; i++)
                {
                    XElement item = labels[DeductionKeys[i]];
                    if (!IsType(item, "null"))
                    {
                        string label = Text(item);
                        Require(!String.IsNullOrWhiteSpace(label) && TextWithinLimit(label, 100));
                        interpretation[i] = label;
                    }
                }
                payload = evaluation["state"];
            }
            else if (command == "commit_deduction" || recoveredResult)
            {
                var result = Object(payload, "state", "score", "ending");
                int points = Number(result["score"]);
                Require(points >= 0 && points <= 100 && points % 25 == 0);
                score = points;
                ending = ReadEnding(result["ending"], points);
                payload = result["state"];
            }

            if (command == "commit_turn")
            {
                var investigation = Object(payload, "state", "reply_text");
                replyText = Text(investigation["reply_text"]);
                Require(!String.IsNullOrWhiteSpace(replyText) && TextWithinLimit(replyText, CommittedReplyLimit));
                payload = investigation["state"];
            }
            var state = Object(payload, "session_id", "scenario_id", "phase", "state_version", "turn_count",
                "title", "public_overview", "location", "background_asset_id", "expression_id", "character", "clues");
            string expressionId = Text(state["expression_id"]);
            Require(expressionId == "normal" || expressionId == "smile" || expressionId == "surprised"
                || expressionId == "worried" || expressionId == "angry");
            var character = Object(state["character"], "id", "name", "role", "portrait_asset_id");
            var publicCharacter = new PublicCharacter(Text(character["id"]), Text(character["name"]),
                Text(character["role"]), Text(character["portrait_asset_id"]));
            string scenarioId = Text(state["scenario_id"]);
            Require(System.Text.RegularExpressions.Regex.IsMatch(scenarioId, @"\ACASE-[0-9]{3}\z")
                && scenarioId != "CASE-000");
            if (current != null && current.ScenarioId != null)
                Require(scenarioId == current.ScenarioId);
            string backgroundAssetId = Text(state["background_asset_id"]);
            int turnCount = Number(state["turn_count"]);
            Require(turnCount >= 0);
            if (command == "commit_turn")
                Require(current != null && turnCount == current.TurnCount + 1);

            string id = Text(state["session_id"]);
            int version = Number(state["state_version"]);
            string phase = Text(state["phase"]);
            Guid sessionGuid;
            Require(Guid.TryParseExact(id, "D", out sessionGuid) && id[14] == '4'
                && id == Text(outer["session_id"]) && version == Number(outer["state_version"]));
            if (IsStart(command))
                Require(current == null && phase == "BRIEFING" && version == 0 && turnCount == 0
                    && (command != "new_game" || scenarioId == "CASE-001")
                    && (command != "load_generated_game" || scenarioId != "CASE-001"));
            else
            {
                Require(current != null && id == current.Id);
                if (recovery)
                {
                    Require(version >= current.Version && turnCount >= current.TurnCount);
                    Require(phase == current.Phase || (current.Phase == "EVALUATING" && phase == "RESULT"
                        && version > current.Version));
                    Require((phase == "RESULT") == (ending != null));
                    if (phase == "RESULT")
                        Require(turnCount == current.TurnCount);
                    if (phase == "INVESTIGATING")
                        Require((replyText == null) == (turnCount == 0));
                }
                else if (command == "get_state")
                    Require(phase == current.Phase && version == current.Version);
                else
                {
                    string nextPhase = "INVESTIGATING";
                    switch (command)
                    {
                        case "close_game":
                            nextPhase = "CLOSED";
                            break;
                        case "start_deduction":
                            Require(current.Phase == "INVESTIGATING" && turnCount == current.TurnCount);
                            nextPhase = "DEDUCTION";
                            break;
                        case "evaluate_deduction":
                            Require(current.Phase == "DEDUCTION" && turnCount == current.TurnCount);
                            nextPhase = "EVALUATING";
                            break;
                        case "cancel_deduction":
                        case "commit_deduction":
                            Require(current.Phase == "EVALUATING" && turnCount == current.TurnCount);
                            nextPhase = command == "cancel_deduction" ? "DEDUCTION" : "RESULT";
                            break;
                        case "return_to_investigation":
                            Require(current.Phase == "DEDUCTION" && turnCount == current.TurnCount);
                            break;
                    }
                    Require(phase == nextPhase && version == current.Version + 1);
                }
            }

            var clues = new List<PublicClue>();
            XElement items = state["clues"];
            Require(IsType(items, "array"));
            foreach (XElement item in items.Elements())
            {
                var clue = Object(item, "id", "title", "canonical_evidence");
                Text(clue["id"]);
                clues.Add(new PublicClue(Text(clue["title"]), Text(clue["canonical_evidence"])));
            }
            Require(phase == "INVESTIGATING" || clues.Count == 0);
            var snapshot = new PublicSession(id, version, turnCount, phase, Text(state["title"]), Text(state["public_overview"]),
                Text(state["location"]), backgroundAssetId, expressionId, publicCharacter, clues.AsReadOnly(), scenarioId);
            return new SessionResponse(snapshot, replyText, proposalId: deductionProposal,
                interpretation: interpretation, score: score, ending: ending);
        }

        private static VoiceProviderStatus ReadVoiceProvider(XElement payload, string providerName)
        {
            var entry = Object(payload, "provider", "settings", "availability");
            string provider = Text(entry["provider"]);
            string settings = Text(entry["settings"]);
            string availability = Text(entry["availability"]);
            Require(provider == providerName || provider == "unknown");
            Require(settings == "configured" || settings == "not_configured" || settings == "configuration_error");
            Require(availability == "available" || availability == "test_available" || availability == "not_configured"
                || availability == "execution_disabled" || availability == "not_connected"
                || availability == "unsupported_provider" || availability == "configuration_error");
            return new VoiceProviderStatus(provider, settings, availability);
        }

        private static EndingDetails ReadEnding(XElement payload, int score)
        {
            var ending = Object(payload, "outcome", "title", "text", "items", "truth_summary", "missing_required_clues");
            Require(Text(ending["outcome"]) == (score == 100 ? "complete" : score >= 50 ? "partial" : "unresolved"));
            var items = Object(ending["items"], DeductionKeys);
            var results = new List<EndingItem>();
            int correctCount = 0;
            foreach (string key in DeductionKeys)
            {
                var item = Object(items[key], "correct", "truth_label", "evidence");
                bool correct = ReadBoolean(item["correct"]);
                if (correct)
                    correctCount++;
                var evidence = ReadEndingEvidence(item["evidence"], false);
                Require(evidence.Count > 0);
                results.Add(new EndingItem(correct, EndingText(item["truth_label"], 100), evidence));
            }
            Require(correctCount * 25 == score);
            return new EndingDetails(EndingText(ending["title"], 100), EndingText(ending["text"], 1200),
                EndingText(ending["truth_summary"], 1200), results.AsReadOnly(),
                ReadEndingEvidence(ending["missing_required_clues"], true));
        }

        private static IList<EndingEvidence> ReadEndingEvidence(XElement value, bool missingOnly)
        {
            Require(IsType(value, "array"));
            var evidence = new List<EndingEvidence>();
            var ids = new HashSet<string>(StringComparer.Ordinal);
            foreach (XElement element in value.Elements())
            {
                var item = Object(element, "id", "title", "text", "acquired");
                bool acquired = ReadBoolean(item["acquired"]);
                Require(evidence.Count < 5 && ids.Add(EndingText(item["id"], 6)) && (!missingOnly || !acquired));
                evidence.Add(new EndingEvidence(EndingText(item["title"], 100), EndingText(item["text"], 1000), acquired));
            }
            return evidence.AsReadOnly();
        }

        private static string EndingText(XElement value, int limit)
        {
            string text = Text(value);
            Require(!String.IsNullOrWhiteSpace(text) && TextWithinLimit(text, limit));
            return text;
        }

        private static bool ReadBoolean(XElement value)
        {
            Require(IsType(value, "boolean") && (value.Value == "true" || value.Value == "false"));
            return value.Value == "true";
        }

        private static HistoryPage ReadHistoryPage(XElement payload, int turnCount, int? beforeTurn)
        {
            Require(!beforeTurn.HasValue || (beforeTurn.Value >= 1 && beforeTurn.Value <= turnCount));
            int end = beforeTurn.HasValue ? beforeTurn.Value - 1 : turnCount;
            int start = Math.Max(0, end - HistoryPageSize);
            var page = Object(payload, "entries", "next_before_turn");
            var entries = new List<HistoryEntry>();
            Require(IsType(page["entries"], "array"));
            foreach (XElement item in page["entries"].Elements())
            {
                var fields = Object(item, "turn", "question", "reply");
                int turn = Number(fields["turn"]);
                Require(entries.Count < end - start && turn == start + entries.Count + 1);
                entries.Add(new HistoryEntry(turn, Text(fields["question"]), Text(fields["reply"])));
            }
            Require(entries.Count == end - start);

            XElement cursor = page["next_before_turn"];
            int? nextBeforeTurn = IsType(cursor, "null") ? (int?)null : Number(cursor);
            Require(nextBeforeTurn == (start == 0 ? (int?)null : start + 1));
            return new HistoryPage(entries.AsReadOnly(), nextBeforeTurn);
        }

        internal static bool TextWithinLimit(string text, int limit)
        {
            int count = 0;
            for (int index = 0; index < text.Length; index++)
            {
                if (++count > limit)
                    return false;
                if (Char.IsSurrogate(text[index]))
                {
                    if (!Char.IsSurrogatePair(text, index))
                        return false;
                    index++;
                }
            }
            return true;
        }

        private static Dictionary<string, XElement> Object(XElement element, params string[] keys)
        {
            Require(IsType(element, "object"));
            var values = new Dictionary<string, XElement>(StringComparer.Ordinal);
            foreach (XElement child in element.Elements())
                values.Add(child.Name.LocalName, child);
            Require(values.Count == keys.Length && Array.TrueForAll(keys, values.ContainsKey));
            return values;
        }

        private static bool IsType(XElement element, string type)
        {
            return (string)element.Attribute("type") == type;
        }

        private static string Text(XElement element)
        {
            Require(IsType(element, "string"));
            return element.Value;
        }

        private static int Number(XElement element)
        {
            int value = 0;
            Require(IsType(element, "number") && int.TryParse(element.Value, NumberStyles.AllowLeadingSign,
                CultureInfo.InvariantCulture, out value));
            return value;
        }

        private static void Require(bool condition)
        {
            if (!condition)
                throw new SessionConnectionException();
        }
    }
}
