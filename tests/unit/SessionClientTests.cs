using System;
using System.Collections.Generic;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Xml;
using System.Xml.Linq;
using VoiceMystery;

internal static class SessionClientTests
{
    private static PublicSession Snapshot(string id, int version, int turn, string phase = "INVESTIGATING")
    {
        return new PublicSession(id, version, turn, phase, "", "", "", "", "normal", null, new PublicClue[0]);
    }

    private static void Assert(bool condition, string description)
    {
        if (!condition)
            throw new InvalidOperationException(description);
    }

    private static XElement Parse(string json)
    {
        using (var reader = JsonReaderWriterFactory.CreateJsonReader(Encoding.UTF8.GetBytes(json),
            XmlDictionaryReaderQuotas.Max))
            return XElement.Load(reader, LoadOptions.PreserveWhitespace);
    }

    private static void Reject(Action call)
    {
        try { call(); }
        catch (SessionConnectionException) { return; }
        throw new InvalidOperationException("Accepted an invalid response.");
    }

    private static void CheckProtocol()
    {
        var request = SessionClient.SerializeRequest("new_generated_game", null,
            new Dictionary<string, object> { { "conditions", new Dictionary<string, string> { { "actor", "主人" } } } }, "one");
        var envelope = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(request));
        Assert((string)envelope["request_id"] == "one" && (string)envelope["command"] == "new_generated_game"
            && envelope["session_id"] == null && envelope["expected_state_version"] == null
            && Encoding.UTF8.GetString(request).Contains("\"actor\":\"主人\""), "Invalid request.");
        Assert(SessionClient.StartTimeout > 5000, "Start used the ordinary timeout.");
        string notice = "{\"protocol_version\":1,\"request_id\":\"one\",\"session_id\":null,\"state_version\":null,"
            + "\"status\":\"fallback\",\"payload\":{\"code\":\"scenario_generation_fallback\","
            + "\"text\":\"シナリオの生成に失敗したため、固定事件に切り替えます。\"}}";
        var signal = new TaskCompletionSource<string>();
        SessionClient.ReceiveFallback(Parse(notice), "one", signal);
        Assert(signal.Task.Result.Length > 0, "Lost fallback.");
        Reject(() => SessionClient.ReceiveFallback(Parse(notice), "one", signal));
        Reject(() => SessionClient.ReceiveFallback(Parse(notice), "old", new TaskCompletionSource<string>()));
        Reject(() => SessionClient.ReceiveFallback(Parse(notice.Replace("scenario_generation_fallback", "other")),
            "one", new TaskCompletionSource<string>()));
        Reject(() => SessionClient.ReceiveFallback(Parse(notice.Replace("固定事件", "別事件")),
            "one", new TaskCompletionSource<string>()));
        string hint = "{\"protocol_version\":1,\"request_id\":\"one\",\"session_id\":\"same\",\"state_version\":7,"
            + "\"status\":\"ok\",\"payload\":{\"kind\":\"general\",\"text\":\"案内\"}}";
        var current = Snapshot("same", 7, 3);
        Func<string, SessionResponse> read = json =>
            SessionClient.ReadResponse(Parse(json), "one", "get_hint", current, null, false, null);
        Assert(read(hint).ReplyText == "案内", "Lost hint.");
        Reject(() => read(hint.Replace("general", "other")));
        Reject(() => read(hint.Replace("same", "old")));
        Reject(() => read(hint.Replace(":7", ":6")));
        Reject(() => read(hint.Replace("案内", " ")));
        string id = Guid.NewGuid().ToString();
        string start = hint.Replace("same", id).Replace(":7", ":0").Replace(
            "\"kind\":\"general\",\"text\":\"案内\"",
            "\"phase\":\"BRIEFING\",\"state_version\":0,\"turn_count\":0,\"session_id\":\"" + id
            + "\",\"scenario_id\":\"CASE-002\",\"title\":\"t\",\"location\":\"l\",\"public_overview\":\"o\","
            + "\"background_asset_id\":\"bg\",\"expression_id\":\"normal\",\"clues\":[],"
            + "\"character\":{\"id\":\"c\",\"name\":\"n\",\"role\":\"r\",\"portrait_asset_id\":\"p\"}");
        Func<string, SessionResponse> briefing = json =>
            SessionClient.ReadResponse(Parse(json), "one", "new_generated_game", null, null, false, null);
        Assert(briefing(start).State.ScenarioId == "CASE-002", "Missing case.");
        Reject(() => briefing(start.Replace("BRIEFING", "RESULT")));
        Reject(() => briefing(start.Replace(":0", ":1")));
        Reject(() => briefing(start.Replace("CASE-002", "../CASE-002")));
        Console.WriteLine("Game start and hint protocol: 16 cases passed");
    }

    private static void CheckCommitReplies()
    {
        string turn = "{\"request_id\":\"one\",\"status\":\"ok\",\"payload\":{\"state\":{\"state_version\":3,"
            + "\"clues\":[{\"id\":\"CL-001\"}]},\"reply_text\":\"reply\"}}";
        string deduction = "{\"request_id\":\"two\",\"status\":\"ok\",\"payload\":{\"state\":{\"state_version\":5},"
            + "\"score\":100,\"ending\":{\"truth_summary\":\"truth\"}}}";
        foreach (string json in new[] { turn, deduction })
        {
            var replay = new SessionClient.CommitReplay("id");
            Assert(!replay.IsDuplicate(Parse(json)), "The first response must be delivered.");
            Assert(replay.IsDuplicate(Parse(json)), "An identical second response must be accepted.");
            Reject(() => replay.IsDuplicate(Parse(json)));
        }
        foreach (string conflict in new[] { turn.Replace("reply", "other"), turn.Replace("CL-001", "CL-002"),
            turn.Replace(":3", ":4"), deduction.Replace("100", "75"), deduction.Replace("truth", "other") })
        {
            var replay = new SessionClient.CommitReplay("id");
            replay.IsDuplicate(Parse(conflict.StartsWith("{\"request_id\":\"one\"") ? turn : deduction));
            Reject(() => replay.IsDuplicate(Parse(conflict)));
        }
        Console.WriteLine("Commit reply comparison: 11 cases passed");
    }

    private static async Task CheckOfflineBridge(bool replay)
    {
        Assert(Environment.GetEnvironmentVariable("VOICEMYSTERY_ALLOW_REAL_API") == "0", "Offline only.");
        var client = new SessionClient();
        var cancel = new TaskCompletionSource<bool>();
        Func<string, Task<bool>> never = text => { throw new InvalidOperationException("Unexpected notice."); };
        try
        {
            var fixedGame = await client.SendAsync("new_game", null);
            Assert(fixedGame.ScenarioId == "CASE-001", "Fixed game.");
            await client.SendAsync("close_game", fixedGame);
            var game = await client.StartGameAsync(new Dictionary<string, string> { { "actor", "主人" } }, null,
                cancel.Task, never);
            Assert(game.ScenarioId == "CASE-002", "First generated game.");
            var investigation = await client.SendAsync("start_investigation", game);
            Assert((await client.GetHintAsync(investigation)).Length > 0, "Hint.");
            if (replay)
            {
                string question = "鍵の記録は？";
                var turn = await client.InvestigateAsync(investigation, question, cancel.Task, () => { });
                Assert(!turn.IsNewTurn && turn.State.IsNextInvestigationTurn(investigation)
                    && turn.State.Clues.Count == 2, "Turn retry changed the state more than once.");
                var history = await client.GetHistoryAsync(turn.State, null);
                Assert(history.Entries.Count == 1 && history.Entries[0].Question == question
                    && history.Entries[0].Reply == turn.ReplyText, "Turn replay changed the history.");
                var secondTurn = await client.InvestigateAsync(turn.State, "監査記録は？", cancel.Task, () => { });
                Assert(secondTurn.State.IsNextInvestigationTurn(turn.State) && secondTurn.State.Clues.Count == 3,
                    "The bridge disconnected or lost evidence.");
                var deduction = await client.SendAsync("start_deduction", secondTurn.State);
                var assessment = await client.EvaluateDeductionAsync(deduction,
                    new[] { "主人", "本鍵", "秘密の隠蔽", "鍵付きの箱" }, cancel.Task, () => { });
                var result = await client.ResolveDeductionAsync(assessment.State, assessment.ProposalId, true);
                Assert(result.State.Phase == "RESULT" && result.State.Version == assessment.State.Version + 1
                    && result.State.TurnCount == 2 && result.Score == 100 && result.Ending.Missing.Count == 0,
                    "Deduction replay changed the ending.");
                investigation = result.State;
                Console.WriteLine("Isolated commit retries: 4 cases passed");
            }
            await client.SendAsync("close_game", investigation);
            var second = await client.StartGameAsync(new Dictionary<string, string>(), null, cancel.Task, never);
            Assert(second.ScenarioId == "CASE-003", "Second generated game.");
            await client.SendAsync("close_game", second);
            var loaded = await client.StartGameAsync(null, "CASE-002", cancel.Task, never);
            Assert(loaded.ScenarioId == game.ScenarioId && loaded.Id != game.Id, "Reload.");
            await client.SendAsync("close_game", loaded);
            int count = 0;
            var fallback = await client.StartGameAsync(new Dictionary<string, string>(), null, cancel.Task,
                text => { count++; return Task.FromResult(true); });
            Assert(count == 1 && fallback.ScenarioId == "CASE-001", "Fallback.");
            Console.WriteLine("Isolated Fake bridge: 6 cases passed");
        }
        finally { client.ShutdownAsync(3000).GetAwaiter().GetResult(); }
    }

    internal static void Main(string[] args)
    {
        var previous = Snapshot("same", 7, 3);
        Assert(Snapshot("same", 8, 4).IsNextInvestigationTurn(previous), "Expected the next confirmed turn.");
        Assert(!Snapshot("old", 8, 4).IsNextInvestigationTurn(previous), "Accepted another session.");
        Assert(!Snapshot("same", 7, 4).IsNextInvestigationTurn(previous), "Accepted an old version.");
        Assert(!Snapshot("same", 9, 4).IsNextInvestigationTurn(previous), "Accepted a skipped version.");
        Assert(!Snapshot("same", 8, 3).IsNextInvestigationTurn(previous), "Accepted an unchanged turn.");
        Assert(!Snapshot("same", 8, 5).IsNextInvestigationTurn(previous), "Accepted a skipped turn.");
        Assert(!Snapshot("same", 8, 4, "DEDUCTION").IsNextInvestigationTurn(previous), "Accepted another phase.");
        Console.WriteLine("Investigation snapshot progression: 7 cases passed");
        CheckProtocol();
        CheckCommitReplies();
        if (args.Length == 1 && (args[0] == "--isolated-fake" || args[0] == "--isolated-replay"))
            CheckOfflineBridge(args[0] == "--isolated-replay").GetAwaiter().GetResult();
    }
}
