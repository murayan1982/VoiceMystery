using System;
using System.Runtime.InteropServices;
using VoiceMystery;

internal static class WaveRecordingTests
{
    private sealed class FakeWaveInput : IWaveInput
    {
        internal int OpenCalls, ResetCalls, UnprepareCalls, CloseCalls;
        internal int UnprepareFailures, CloseFailures;
        internal bool FailStart;
        private IntPtr buffer;
        private readonly IntPtr handle = new IntPtr(123);

        public uint Open(out IntPtr device)
        {
            OpenCalls++;
            device = handle;
            return 0;
        }

        public uint Prepare(IntPtr device, IntPtr header)
        {
            buffer = ((WaveRecording.WaveHeader)Marshal.PtrToStructure(header, typeof(WaveRecording.WaveHeader))).Data;
            Marshal.WriteByte(buffer, 42);
            return 0;
        }

        public uint AddBuffer(IntPtr device, IntPtr header)
        {
            var waveHeader = (WaveRecording.WaveHeader)Marshal.PtrToStructure(header, typeof(WaveRecording.WaveHeader));
            waveHeader.BytesRecorded = 2;
            Marshal.StructureToPtr(waveHeader, header, false);
            return 0;
        }

        public uint Start(IntPtr device) { return FailStart ? 1u : 0u; }
        public uint Reset(IntPtr device) { ResetCalls++; return 0; }

        public uint Unprepare(IntPtr device, IntPtr header)
        {
            UnprepareCalls++;
            var waveHeader = (WaveRecording.WaveHeader)Marshal.PtrToStructure(header, typeof(WaveRecording.WaveHeader));
            Assert(waveHeader.Data == buffer && Marshal.ReadByte(buffer) == 42, "Driver-owned data was not retained");
            return UnprepareCalls <= UnprepareFailures ? 33u : 0u;
        }

        public uint Close(IntPtr device)
        {
            CloseCalls++;
            Assert(device == handle, "Close lost the original device handle");
            return CloseCalls <= CloseFailures ? 33u : 0u;
        }
    }

    private static void Assert(bool condition, string message)
    {
        if (!condition)
            throw new Exception(message);
    }

    private static void AssertStartRejected(RecordingCapture capture, FakeWaveInput input)
    {
        int openCalls = input.OpenCalls;
        try { capture.Start(); }
        catch (InvalidOperationException)
        {
            Assert(!capture.CanStart && input.OpenCalls == openCalls, "A second device was opened");
            return;
        }
        throw new Exception("Start should be rejected while the microphone is still owned");
    }

    private static void TransientUnprepareFailure()
    {
        var input = new FakeWaveInput { UnprepareFailures = 1 };
        var capture = new RecordingCapture(input);
        capture.Start();
        byte[] wav = capture.Finish();
        Assert(wav.Length == 46 && wav[44] == 42, "Finish lost the recorded sample");
        Assert(capture.IsReleasing && input.CloseCalls == 0, "Close ran while the driver owned the buffer");
        AssertStartRejected(capture, input);
        capture.RetryRelease();
        Assert(capture.CanStart && input.UnprepareCalls == 2 && input.CloseCalls == 1, "Retry did not release capture");
        capture.RetryRelease();
        Assert(!capture.Cancel() && capture.Finish() == null && input.CloseCalls == 1, "Released capture was closed twice");
        capture.Start();
        Assert(capture.Cancel() && capture.CanStart && input.CloseCalls == 2, "Recording could not resume");
    }

    private static void TransientCloseFailure()
    {
        var input = new FakeWaveInput { CloseFailures = 1 };
        var capture = new RecordingCapture(input);
        capture.Start();
        capture.Cancel();
        Assert(capture.IsReleasing && input.UnprepareCalls == 1, "Close failure lost the handle");
        AssertStartRejected(capture, input);
        capture.RetryRelease();
        capture.RetryRelease();
        Assert(capture.CanStart && input.UnprepareCalls == 1 && input.ResetCalls == 1 && input.CloseCalls == 2,
            "Close retry repeated a completed release step");
    }

    private static void PermanentFailureAfterStartupFailure()
    {
        var input = new FakeWaveInput { FailStart = true, UnprepareFailures = RecordingCapture.ReleaseAttempts };
        var capture = new RecordingCapture(input);
        try { capture.Start(); }
        catch (InvalidOperationException) { }
        Assert(capture.IsReleasing, "Startup failure dropped the partially acquired capture");
        for (int attempt = 0; attempt < RecordingCapture.ReleaseAttempts; attempt++)
            capture.RetryRelease();
        Assert(capture.ReleaseFailed && !capture.IsReleasing && input.CloseCalls == 0, "Permanent failure did not block recording");
        Assert(input.UnprepareCalls == RecordingCapture.ReleaseAttempts, "Retries were not bounded");
        AssertStartRejected(capture, input);
    }

    internal static void Main()
    {
        TransientUnprepareFailure();
        TransientCloseFailure();
        PermanentFailureAfterStartupFailure();
        Console.WriteLine("WinMM fault injection: 3 passed");
    }
}
