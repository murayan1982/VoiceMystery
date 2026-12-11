using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.Serialization.Json;
using System.Text;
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
        internal readonly int Version;
        internal readonly string Phase;
        internal readonly string Title;
        internal readonly string Overview;
        internal readonly string Location;
        internal readonly string BackgroundAssetId;
        internal readonly PublicCharacter Character;
        internal readonly IList<PublicClue> Clues;

        internal PublicSession(string id, int version, string phase, string title, string overview,
            string location, string backgroundAssetId, PublicCharacter character, IList<PublicClue> clues)
        {
            Id = id;
            Version = version;
            Phase = phase;
            Title = title;
            Overview = overview;
            Location = location;
            BackgroundAssetId = backgroundAssetId;
            Character = character;
            Clues = clues;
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

    internal sealed class SessionResponse
    {
        internal readonly PublicSession State;
        internal readonly string ReplyText;

        internal SessionResponse(PublicSession state, string replyText)
        {
            State = state;
            ReplyText = replyText;
        }
    }

    internal sealed class SessionConnectionException : Exception
    {
        internal SessionConnectionException() : base("Session connection failed.") { }
    }

    // The window serializes requests. Transport tasks never mutate client ownership.
    internal sealed class SessionClient
    {
        private const int RequestTimeout = 5000;
        private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
        private static readonly HashSet<string> ErrorCodes = new HashSet<string>(StringComparer.Ordinal)
        {
            "invalid_request", "unsupported_protocol", "unknown_command", "scenario_invalid",
            "session_mismatch", "state_conflict", "invalid_phase", "internal_error"
        };

        internal static readonly string RepositoryRoot = Path.GetFullPath(
            Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", ".."));
        private Process process;
        private Task stopping;
        private string lastSessionId;

        internal async Task<PublicSession> SendAsync(string command, PublicSession current)
        {
            return (await SendRequestAsync(command, current, null)).State;
        }

        internal Task<SessionResponse> InvestigateAsync(PublicSession current, string text)
        {
            return SendRequestAsync("investigate", current, text);
        }

        private async Task<SessionResponse> SendRequestAsync(string command, PublicSession current, string text)
        {
            try
            {
                if (stopping != null)
                {
                    await stopping;
                    stopping = null;
                }
                if (process == null && command == "new_game")
                    StartProcess();
                Require(process != null);
                SessionResponse response = await ExchangeAsync(process, command, current, RequestTimeout, text);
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
                // Any other failure leaves the command result unknown.
            }
            await AbortAsync();
            throw new SessionConnectionException();
        }

        internal async Task ShutdownAsync(int milliseconds)
        {
            Process child = process;
            if (child == null || milliseconds <= 0)
            {
                await AbortAsync();
                return;
            }

            Stopwatch timer = Stopwatch.StartNew();
            try
            {
                await ExchangeAsync(child, "shutdown", null, milliseconds);
                int remaining = Math.Max(0, milliseconds - (int)timer.ElapsedMilliseconds);
                await Task.Run(() => child.WaitForExit(remaining));
            }
            catch (Exception)
            {
                // A failed shutdown exchange still leads to process reclamation.
            }
            await AbortAsync();
        }

        internal Task AbortAsync()
        {
            if (process == null)
                return stopping ?? Task.FromResult(false);
            Process child = process;
            process = null;
            stopping = Task.Run(() =>
            {
                using (child)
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
            process = Process.Start(start);
            Require(process != null);
            process.ErrorDataReceived += (sender, args) => { };
            process.BeginErrorReadLine();
        }

        private static async Task<SessionResponse> ExchangeAsync(Process child, string command,
            PublicSession current, int milliseconds, string text = null)
        {
            string requestId = Guid.NewGuid().ToString();
            var payload = new Dictionary<string, object>();
            if (command == "investigate")
                payload.Add("text", text);
            var request = new Dictionary<string, object>
            {
                { "protocol_version", 1 }, { "request_id", requestId },
                { "session_id", current == null ? null : current.Id },
                { "expected_state_version", current == null || command == "get_state" ? (int?)null : current.Version },
                { "command", command }, { "payload", payload }
            };
            byte[] bytes = Utf8.GetBytes(new JavaScriptSerializer().Serialize(request) + "\n");
            Task<string> read = Task.Run(() =>
            {
                Stream input = child.StandardInput.BaseStream;
                input.Write(bytes, 0, bytes.Length);
                input.Flush();
                return child.StandardOutput.ReadLine();
            });
            using (var timeout = new System.Threading.CancellationTokenSource())
            {
                if (await Task.WhenAny(read, Task.Delay(milliseconds, timeout.Token)) != read)
                {
                    // The caller reclaims the process, which releases this read.
                    ObserveFault(read);
                    throw new SessionConnectionException();
                }
                timeout.Cancel();
            }
            return ReadResponse(await read, requestId, command, current);
        }

        private static void ObserveFault(Task task)
        {
            task.ContinueWith(failed => GC.KeepAlive(failed.Exception), TaskContinuationOptions.OnlyOnFaulted);
        }

        private static SessionResponse ReadResponse(string line, string requestId, string command, PublicSession current)
        {
            Require(line != null);
            XElement root;
            using (XmlDictionaryReader reader = JsonReaderWriterFactory.CreateJsonReader(
                Utf8.GetBytes(line), XmlDictionaryReaderQuotas.Max))
                root = XElement.Load(reader, LoadOptions.PreserveWhitespace);
            Dictionary<string, XElement> outer = Object(root, "protocol_version", "request_id", "session_id",
                "status", "state_version", "payload");
            Require(Number(outer["protocol_version"]) == 1 && Text(outer["request_id"]) == requestId);

            string status = Text(outer["status"]);
            XElement payload = outer["payload"];
            if (status == "error")
            {
                Require(IsType(outer["session_id"], "null") && IsType(outer["state_version"], "null"));
                string code = Text(Object(payload, "code")["code"]);
                Require(ErrorCodes.Contains(code) || (command == "investigate"
                    && (code == "conversation_unavailable" || code == "reply_invalid")));
                throw new SessionRejectedException(code);
            }
            Require(status == "ok");
            if (command == "shutdown")
            {
                Require(IsType(outer["session_id"], "null") && IsType(outer["state_version"], "null"));
                Object(payload);
                return null;
            }

            string replyText = null;
            if (command == "investigate")
            {
                var investigation = Object(payload, "state", "reply_text");
                replyText = Text(investigation["reply_text"]);
                Require(!String.IsNullOrWhiteSpace(replyText) && TextWithinLimit(replyText, 800));
                payload = investigation["state"];
            }
            var state = Object(payload, "session_id", "scenario_id", "phase", "state_version", "turn_count",
                "title", "public_overview", "location", "background_asset_id", "character", "clues");
            var character = Object(state["character"], "id", "name", "role", "portrait_asset_id");
            var publicCharacter = new PublicCharacter(Text(character["id"]), Text(character["name"]),
                Text(character["role"]), Text(character["portrait_asset_id"]));
            Text(state["scenario_id"]);
            string backgroundAssetId = Text(state["background_asset_id"]);
            Require(Number(state["turn_count"]) >= 0);

            string id = Text(state["session_id"]);
            int version = Number(state["state_version"]);
            string phase = Text(state["phase"]);
            Guid sessionGuid;
            Require(Guid.TryParseExact(id, "D", out sessionGuid) && id[14] == '4'
                && id == Text(outer["session_id"]) && version == Number(outer["state_version"]));
            if (command == "new_game")
                Require(phase == "BRIEFING" && version == 0);
            else
            {
                Require(current != null && id == current.Id);
                if (command == "get_state")
                    Require(phase == current.Phase && version == current.Version);
                else
                    Require(phase == (command == "close_game" ? "CLOSED" : "INVESTIGATING")
                        && version == current.Version + 1);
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
            var snapshot = new PublicSession(id, version, phase, Text(state["title"]), Text(state["public_overview"]),
                Text(state["location"]), backgroundAssetId, publicCharacter, clues.AsReadOnly());
            return new SessionResponse(snapshot, replyText);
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
