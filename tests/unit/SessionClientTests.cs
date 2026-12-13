using System;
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

    internal static void Main()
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
    }
}
