using System;
using System.Collections.Generic;
using VoiceMystery;

internal static class HandsFreeCaptureTests
{
    private sealed class FakeInput : IWaveInput
    {
        internal bool FailFirstUnprepare = true;
        internal bool FailCloseOnce = true;
        internal int Opens, Closes;
        internal readonly Dictionary<IntPtr, int> Releases = new Dictionary<IntPtr, int>();
        private IntPtr first;

        public uint Open(out IntPtr device) { Opens++; device = new IntPtr(7); return 0; }
        public uint Prepare(IntPtr device, IntPtr header)
        {
            if (first == IntPtr.Zero)
                first = header;
            Releases.Add(header, 0);
            return 0;
        }
        public uint AddBuffer(IntPtr device, IntPtr header) { return 0; }
        public uint Start(IntPtr device) { return 0; }
        public uint Reset(IntPtr device) { return 0; }
        public uint Unprepare(IntPtr device, IntPtr header)
        {
            Releases[header]++;
            return FailFirstUnprepare && header == first ? 33u : 0u;
        }
        public uint Close(IntPtr device)
        {
            Closes++;
            Assert(device == new IntPtr(7), "Wrong handle during close retry");
            return FailCloseOnce && Closes == 1 ? 33u : 0u;
        }
    }

    private static void Assert(bool condition, string message)
    {
        if (!condition)
            throw new Exception(message);
    }

    private static byte[] Frame(short sample)
    {
        var frame = new byte[SpeechDetector.FrameBytes];
        for (int index = 0; index < frame.Length; index += 2)
        {
            frame[index] = unchecked((byte)sample);
            frame[index + 1] = unchecked((byte)(sample >> 8));
        }
        return frame;
    }

    private static void Feed(SpeechDetector detector, byte[] frame, int count)
    {
        for (int index = 0; index < count; index++)
            Assert(detector.AddFrame(frame) == null, "Phrase finished too soon");
    }

    private static void SilenceNoiseAndTwoPhrases()
    {
        var quiet = Frame(50);
        var loud = Frame(1200);
        for (int turn = 0; turn < 2; turn++)
        {
            using (var detector = new SpeechDetector())
            {
                Feed(detector, quiet, 1600);
                Feed(detector, loud, 4);
                Feed(detector, quiet, 60);
                Assert(!detector.IsSpeaking, "A short noise triggered speech");
                Feed(detector, loud, 5);
                Assert(detector.IsSpeaking, "Expected a candidate after 100 ms");
                Feed(detector, quiet, 2);
                Feed(detector, loud, 7);
                Feed(detector, quiet, 60);
                Assert(!detector.IsSpeaking, "An undersized candidate was not discarded");
                Feed(detector, loud, 8);
                Feed(detector, quiet, 2);
                Feed(detector, loud, 5);
                Feed(detector, quiet, 59);
                byte[] wave = detector.AddFrame(quiet);
                Assert(wave != null && wave.Length == 44 + 35 * SpeechDetector.FrameBytes,
                    "Expected 200 ms pre-roll, 260 ms voiced audio, a short pause and 200 ms trailing audio");
                Assert(BitConverter.ToInt16(wave, 44) == 50, "Pre-roll samples lost");
                Assert(detector.AddFrame(loud) == null, "Completed capture submitted again");
            }
        }
    }

    private static void MaximumDuration()
    {
        using (var detector = new SpeechDetector())
        {
            var loud = Frame(1200);
            Feed(detector, loud, 1499);
            byte[] wav = detector.AddFrame(loud);
            Assert(wav != null && wav.Length == 960044, "Expected exact 30-second frame cap");
            Assert(detector.AddFrame(loud) == null, "Max duration submitted twice");
        }
    }

    private static void MultipleBufferOwnership()
    {
        var input = new FakeInput();
        var recording = new RecordingCapture(input);
        recording.StartHandsFree();
        Assert(recording.IsHandsFree && input.Releases.Count == 16, "Missing buffers");
        try { recording.Start(); }
        catch (InvalidOperationException) { }
        Assert(input.Opens == 1, "Manual capture opened a second microphone");
        recording.Cancel();
        Assert(!recording.CanStart && recording.IsReleasing && input.Closes == 0,
            "Driver-owned buffer was discarded");
        input.FailFirstUnprepare = false;
        recording.RetryRelease();
        Assert(!recording.CanStart && input.Closes == 1, "Failed close released the ownership");
        recording.RetryRelease();
        Assert(recording.CanStart && input.Closes == 2, "Close retry did not recover");
        int retriedBuffers = 0;
        foreach (int releases in input.Releases.Values)
        {
            Assert(releases == 1 || releases == 2, "Unexpected unprepare count");
            if (releases == 2)
                retriedBuffers++;
        }
        Assert(retriedBuffers == 1, "Completed unprepare steps were repeated");
    }

    private static void SpokenCue()
    {
        foreach (string separator in new[] { " ", "　", "\t", "、", "。", ",", ":", "：" })
            Assert(HandsFreeQuestion.FromTranscript(" 質問です" + separator + " 予備鍵はどこ？ ")
                == "予備鍵はどこ？", "Valid cue did not return the question body");

        foreach (string invalid in new[] { null, "", "予備鍵を教えて", "質問です", "質問です、 。",
            "前置き。質問です、予備鍵を教えて", "質問ですか、予備鍵を教えて", "質問です・本文",
            "質問です、a\u0000b", "質問です、\ud800", "質問です、" + new string('a', 1001) })
            Assert(HandsFreeQuestion.FromTranscript(invalid) == null, "An invalid cue or question was accepted");

        string maximum = new string('a', 1000);
        Assert(HandsFreeQuestion.FromTranscript("質問です " + maximum) == maximum,
            "The text limit must apply to the question body");
    }

    internal static void Main()
    {
        SilenceNoiseAndTwoPhrases();
        MaximumDuration();
        MultipleBufferOwnership();
        SpokenCue();
        Console.WriteLine("Hands-free detector, WinMM and spoken cue: 4 passed");
    }
}
