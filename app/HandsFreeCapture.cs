/* Adapted from DesktopMina v5.0.0 (55349f77bb3a9e9ef884e7bf597866ba4d74bb88).
 * https://github.com/murayan1982/DesktopMina/blob/55349f77bb3a9e9ef884e7bf597866ba4d74bb88/HandsFreeCapture.cs
 * https://github.com/murayan1982/DesktopMina/blob/55349f77bb3a9e9ef884e7bf597866ba4d74bb88/SpeechDetector.cs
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
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

namespace VoiceMystery
{
    internal sealed class HandsFreeCapture : IWaveCapture
    {
        private const int BufferCount = 16;
        private const uint BufferDone = 1;

        private sealed class Buffer
        {
            public IntPtr Data;
            public IntPtr Header;
            public bool Prepared;
        }

        private readonly Buffer[] buffers = new Buffer[BufferCount];
        private readonly SpeechDetector detector = new SpeechDetector();
        private readonly Stopwatch lastFrame = new Stopwatch();
        private IntPtr device;
        private int next;

        private readonly IWaveInput input;

        internal HandsFreeCapture(IWaveInput input)
        {
            this.input = input;
        }

        public void Start()
        {
            IntPtr opened;
            WaveRecording.Check(input.Open(out opened));
            device = opened;
            for (int i = 0; i < buffers.Length; i++)
            {
                var buffer = new Buffer();
                buffers[i] = buffer;
                buffer.Data = Marshal.AllocHGlobal(SpeechDetector.FrameBytes);
                buffer.Header = Marshal.AllocHGlobal((int)WaveRecording.HeaderSize);
                Marshal.StructureToPtr(new WaveRecording.WaveHeader
                {
                    Data = buffer.Data, BufferLength = SpeechDetector.FrameBytes
                }, buffer.Header, false);
                WaveRecording.Check(input.Prepare(device, buffer.Header));
                buffer.Prepared = true;
                Queue(buffer);
            }
            WaveRecording.Check(input.Start(device));
            lastFrame.Start();
        }

        public bool IsSpeaking { get { return detector.IsSpeaking; } }

        // Called from the window dispatcher. No WinMM callbacks are needed.
        public byte[] Poll()
        {
            for (var i = 0; i < buffers.Length; i++)
            {
                var buffer = buffers[next];
                var header = (WaveRecording.WaveHeader)Marshal.PtrToStructure(buffer.Header, typeof(WaveRecording.WaveHeader));
                if ((header.Flags & BufferDone) == 0)
                    break;
                if (header.BytesRecorded != SpeechDetector.FrameBytes)
                    throw new InvalidOperationException("The microphone returned an incomplete frame.");
                lastFrame.Restart();
                var frame = new byte[SpeechDetector.FrameBytes];
                Marshal.Copy(buffer.Data, frame, 0, frame.Length);
                var complete = detector.AddFrame(frame);
                if (complete != null)
                    return complete;
                Queue(buffer);
                next = (next + 1) % buffers.Length;
            }
            if (lastFrame.ElapsedMilliseconds >= 2000)
                throw new InvalidOperationException("The microphone stopped delivering frames.");
            return null;
        }

        private void Queue(Buffer buffer)
        {
            WaveRecording.Check(input.AddBuffer(device, buffer.Header));
        }

        public bool TryRelease()
        {
            if (device != IntPtr.Zero)
            {
                if (Array.Exists(buffers, buffer => buffer != null && buffer.Prepared))
                    input.Reset(device);

                bool driverOwnsBuffer = false;
                foreach (Buffer buffer in buffers)
                {
                    if (buffer == null || !buffer.Prepared)
                        continue;
                    if (input.Unprepare(device, buffer.Header) == 0)
                        buffer.Prepared = false;
                    else
                        driverOwnsBuffer = true;
                }
                if (driverOwnsBuffer || input.Close(device) != 0)
                    return false;
                device = IntPtr.Zero;
            }
            for (int index = 0; index < buffers.Length; index++)
            {
                Buffer buffer = buffers[index];
                if (buffer == null)
                    continue;
                Marshal.FreeHGlobal(buffer.Header);
                Marshal.FreeHGlobal(buffer.Data);
                buffers[index] = null;
            }
            detector.Dispose();
            return true;
        }
    }

    internal static class HandsFreeQuestion
    {
        private const string Cue = "質問です";
        private const string Separators = "、。,:：";

        internal static string FromTranscript(string transcript)
        {
            if (transcript == null)
                return null;

            string text = transcript.Trim();
            if (text.Length <= Cue.Length || !text.StartsWith(Cue, StringComparison.Ordinal)
                || !IsSeparator(text[Cue.Length]))
                return null;

            int start = Cue.Length + 1;
            while (start < text.Length && IsSeparator(text[start]))
                start++;
            if (start == text.Length)
                return null;

            string question = text.Substring(start);
            if (!SessionClient.TextWithinLimit(question, 1000))
                return null;
            foreach (char character in question)
            {
                if ((character < ' ' && character != '\t' && character != '\r' && character != '\n')
                    || character == '\ufffe' || character == '\uffff')
                    return null;
            }
            return question;
        }

        private static bool IsSeparator(char character)
        {
            return Char.IsWhiteSpace(character) || Separators.IndexOf(character) >= 0;
        }
    }

    internal sealed class SpeechDetector : IDisposable
    {
        // Prototype defaults. Tune the RMS threshold and silence duration with a real microphone.
        internal const double SpeechRmsThreshold = 0.025;
        internal const int EndSilenceMilliseconds = 1200;
        internal const int FrameMilliseconds = 20;
        internal const int LeadInMilliseconds = 200;
        internal const int StartSpeechMilliseconds = 100;
        // Opening a candidate is faster than qualifying it for transcription.
        internal const int MinimumVoicedMilliseconds = 260;
        internal const int FrameBytes = WaveRecording.SampleRate * WaveRecording.BytesPerSample * FrameMilliseconds / 1000;
        private const int MaxBytes = WaveRecording.SampleRate * WaveRecording.BytesPerSample * WaveRecording.LimitSeconds;

        private readonly Queue<byte[]> leadIn = new Queue<byte[]>();
        private MemoryStream phrase;
        private int loudFrames;
        private int quietFrames;
        private bool completed;

        public bool IsSpeaking { get { return phrase != null; } }

        public byte[] AddFrame(byte[] frame)
        {
            if (completed)
                return null;
            if (frame.Length != FrameBytes)
                throw new ArgumentException("Unexpected PCM frame length.", "frame");
            var loud = IsLoud(frame);
            if (leadIn.Count == (LeadInMilliseconds + StartSpeechMilliseconds) / FrameMilliseconds)
                leadIn.Dequeue();
            leadIn.Enqueue(frame);
            if (!IsSpeaking)
            {
                loudFrames = loud ? loudFrames + 1 : 0;
                if (loudFrames < StartSpeechMilliseconds / FrameMilliseconds)
                    return null;
                phrase = new MemoryStream();
                foreach (var bufferedFrame in leadIn)
                    Append(bufferedFrame);
                return null;
            }

            Append(frame);
            if (loud)
                loudFrames++;
            quietFrames = loud ? 0 : quietFrames + 1;
            if (phrase.Length < MaxBytes && quietFrames < EndSilenceMilliseconds / FrameMilliseconds)
                return null;

            if (loudFrames < MinimumVoicedMilliseconds / FrameMilliseconds)
            {
                // Keep listening after a brief burst. Pre-roll and trailing silence do not count.
                phrase.Dispose();
                phrase = null;
                loudFrames = 0;
                quietFrames = 0;
                return null;
            }

            if (quietFrames >= EndSilenceMilliseconds / FrameMilliseconds)
                phrase.SetLength(phrase.Length - (EndSilenceMilliseconds - LeadInMilliseconds) / FrameMilliseconds * FrameBytes);
            var wave = WaveRecording.EncodeWave(phrase.GetBuffer(), (int)phrase.Length);
            Dispose();
            return wave;
        }

        public void Dispose()
        {
            completed = true;
            leadIn.Clear();
            if (phrase != null)
            {
                phrase.Dispose();
                phrase = null;
            }
        }

        private void Append(byte[] frame)
        {
            phrase.Write(frame, 0, frame.Length);
        }

        private static bool IsLoud(byte[] frame)
        {
            long squares = 0;
            for (int i = 0; i < frame.Length; i += WaveRecording.BytesPerSample)
            {
                var sample = (short)(frame[i] | (frame[i + 1] << 8));
                squares += (long)sample * sample;
            }
            var threshold = SpeechRmsThreshold * 32768;
            return squares >= threshold * threshold * (frame.Length / WaveRecording.BytesPerSample);
        }
    }
}
