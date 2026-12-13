/* Adapted from DesktopMina v5.0.0, WaveRecording.cs at 55349f77bb3a9e9ef884e7bf597866ba4d74bb88.
 * https://github.com/murayan1982/DesktopMina/blob/55349f77bb3a9e9ef884e7bf597866ba4d74bb88/WaveRecording.cs
 *
 * MIT License
 *
 * Copyright (c) 2026 murayan1982
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace VoiceMystery
{
    internal sealed class WaveRecording : IWaveCapture
    {
        internal const int LimitSeconds = 30;
        internal const int SampleRate = 16000;
        internal const int BytesPerSample = 2;
        private const int BufferSize = SampleRate * BytesPerSample * LimitSeconds;
        private IntPtr device;
        private IntPtr buffer;
        private IntPtr header;
        private bool prepared;

        private readonly IWaveInput input;

        internal WaveRecording(IWaveInput input)
        {
            this.input = input;
        }

        public void Start()
        {
            IntPtr opened;
            Check(input.Open(out opened));
            device = opened;
            buffer = Marshal.AllocHGlobal(BufferSize);
            header = Marshal.AllocHGlobal((int)HeaderSize);
            Marshal.StructureToPtr(new WaveHeader { Data = buffer, BufferLength = BufferSize }, header, false);
            Check(input.Prepare(device, header));
            prepared = true;
            Check(input.AddBuffer(device, header));
            Check(input.Start(device));
        }

        internal bool BufferCompleted
        {
            get
            {
                if (header == IntPtr.Zero)
                    return false;
                const uint WaveHeaderDone = 1;
                var captured = (WaveHeader)Marshal.PtrToStructure(header, typeof(WaveHeader));
                return (captured.Flags & WaveHeaderDone) != 0;
            }
        }

        public byte[] Stop()
        {
            Check(input.Reset(device));
            var captured = (WaveHeader)Marshal.PtrToStructure(header, typeof(WaveHeader));
            var length = (int)Math.Min(captured.BytesRecorded, BufferSize);
            length -= length % BytesPerSample;
            if (length == 0)
                return null;

            var samples = new byte[length];
            Marshal.Copy(buffer, samples, 0, length);
            return EncodeWave(samples, length);
        }

        internal static byte[] EncodeWave(byte[] samples, int length)
        {
            using (var wave = new MemoryStream(44 + length))
            using (var writer = new BinaryWriter(wave))
            {
                writer.Write(Encoding.ASCII.GetBytes("RIFF"));
                writer.Write(36 + length);
                writer.Write(Encoding.ASCII.GetBytes("WAVEfmt "));
                writer.Write(16);
                writer.Write((ushort)1);
                writer.Write((ushort)1);
                writer.Write(SampleRate);
                writer.Write(SampleRate * BytesPerSample);
                writer.Write((ushort)BytesPerSample);
                writer.Write((ushort)16);
                writer.Write(Encoding.ASCII.GetBytes("data"));
                writer.Write(length);
                writer.Write(samples, 0, length);
                return wave.ToArray();
            }
        }

        public bool TryRelease()
        {
            if (device != IntPtr.Zero)
            {
                if (prepared)
                {
                    input.Reset(device);
                    if (input.Unprepare(device, header) != 0)
                        return false;
                    prepared = false;
                }
                if (input.Close(device) != 0)
                    return false;
                device = IntPtr.Zero;
            }
            if (header != IntPtr.Zero)
            {
                Marshal.FreeHGlobal(header);
                header = IntPtr.Zero;
            }
            if (buffer != IntPtr.Zero)
            {
                Marshal.FreeHGlobal(buffer);
                buffer = IntPtr.Zero;
            }
            return true;
        }

        internal static void Check(uint result)
        {
            if (result != 0)
                throw new InvalidOperationException("The Windows microphone could not be used.");
        }

        [StructLayout(LayoutKind.Sequential)]
        internal struct WaveHeader
        {
            public IntPtr Data;
            public uint BufferLength, BytesRecorded;
            public UIntPtr User;
            public uint Flags, Loops;
            public IntPtr Next;
            public UIntPtr Reserved;
        }

        internal static readonly uint HeaderSize = (uint)Marshal.SizeOf(typeof(WaveHeader));

    }

    internal interface IWaveCapture
    {
        void Start();
        bool TryRelease();
    }

    internal interface IWaveInput
    {
        uint Open(out IntPtr device);
        uint Prepare(IntPtr device, IntPtr header);
        uint AddBuffer(IntPtr device, IntPtr header);
        uint Start(IntPtr device);
        uint Reset(IntPtr device);
        uint Unprepare(IntPtr device, IntPtr header);
        uint Close(IntPtr device);
    }

    internal sealed class WinMmWaveInput : IWaveInput
    {
        public uint Open(out IntPtr device)
        {
            var format = new WaveFormat
            {
                FormatTag = 1, Channels = 1, SamplesPerSecond = WaveRecording.SampleRate,
                BytesPerSecond = WaveRecording.SampleRate * WaveRecording.BytesPerSample,
                BlockAlign = WaveRecording.BytesPerSample, BitsPerSample = 16
            };
            return waveInOpen(out device, new UIntPtr(uint.MaxValue), ref format, IntPtr.Zero, IntPtr.Zero, 0);
        }

        public uint Prepare(IntPtr device, IntPtr header) { return waveInPrepareHeader(device, header, WaveRecording.HeaderSize); }
        public uint AddBuffer(IntPtr device, IntPtr header) { return waveInAddBuffer(device, header, WaveRecording.HeaderSize); }
        public uint Start(IntPtr device) { return waveInStart(device); }
        public uint Reset(IntPtr device) { return waveInReset(device); }
        public uint Unprepare(IntPtr device, IntPtr header) { return waveInUnprepareHeader(device, header, WaveRecording.HeaderSize); }
        public uint Close(IntPtr device) { return waveInClose(device); }

        [StructLayout(LayoutKind.Sequential, Pack = 2)]
        private struct WaveFormat
        {
            public ushort FormatTag, Channels;
            public uint SamplesPerSecond, BytesPerSecond;
            public ushort BlockAlign, BitsPerSample, ExtraSize;
        }

        [DllImport("winmm.dll")] private static extern uint waveInOpen(out IntPtr device, UIntPtr deviceId, ref WaveFormat format, IntPtr callback, IntPtr instance, uint flags);
        [DllImport("winmm.dll")] private static extern uint waveInPrepareHeader(IntPtr device, IntPtr header, uint size);
        [DllImport("winmm.dll")] private static extern uint waveInAddBuffer(IntPtr device, IntPtr header, uint size);
        [DllImport("winmm.dll")] private static extern uint waveInStart(IntPtr device);
        [DllImport("winmm.dll")] private static extern uint waveInReset(IntPtr device);
        [DllImport("winmm.dll")] private static extern uint waveInUnprepareHeader(IntPtr device, IntPtr header, uint size);
        [DllImport("winmm.dll")] private static extern uint waveInClose(IntPtr device);
    }

    // The dispatcher owns this lifetime, including captures that failed partway through startup.
    internal sealed class RecordingCapture
    {
        internal const int ReleaseIntervalMilliseconds = 100;
        internal const int ReleaseAttempts = 8;
        private readonly IWaveInput input;
        private IWaveCapture owner;
        private int remainingAttempts;

        internal RecordingCapture(IWaveInput input)
        {
            this.input = input;
        }

        internal bool CanStart { get { return owner == null; } }
        internal bool IsRecording { get; private set; }
        internal bool IsReleasing { get { return owner != null && !IsRecording && remainingAttempts > 0; } }
        internal bool ReleaseFailed { get { return owner != null && !IsRecording && remainingAttempts == 0; } }
        internal bool BufferCompleted { get { return IsRecording && owner is WaveRecording && ((WaveRecording)owner).BufferCompleted; } }
        internal bool IsHandsFree { get { return IsRecording && owner is HandsFreeCapture; } }
        internal bool IsSpeaking { get { return IsHandsFree && ((HandsFreeCapture)owner).IsSpeaking; } }

        internal void StartHandsFree()
        {
            Start(new HandsFreeCapture(input));
        }

        internal byte[] PollHandsFree()
        {
            return IsHandsFree ? ((HandsFreeCapture)owner).Poll() : null;
        }

        internal void Start()
        {
            Start(new WaveRecording(input));
        }

        private void Start(IWaveCapture capture)
        {
            if (!CanStart)
                throw new InvalidOperationException("The microphone is still owned by an earlier recording.");
            owner = capture;
            try
            {
                owner.Start();
                IsRecording = true;
            }
            catch
            {
                BeginRelease();
                throw;
            }
        }

        internal byte[] Finish()
        {
            if (!IsRecording || !(owner is WaveRecording))
                return null;
            try { return ((WaveRecording)owner).Stop(); }
            finally { BeginRelease(); }
        }

        internal bool Cancel()
        {
            if (!IsRecording)
                return false;
            BeginRelease();
            return true;
        }

        internal void RetryRelease()
        {
            if (!IsReleasing)
                return;
            remainingAttempts--;
            if (owner.TryRelease())
                owner = null;
        }

        private void BeginRelease()
        {
            IsRecording = false;
            remainingAttempts = ReleaseAttempts;
            RetryRelease();
        }
    }
}
