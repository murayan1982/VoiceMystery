using System;
using System.IO;
using System.Runtime.ExceptionServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Media;

namespace VoiceMystery
{
    internal static class ReplyPlayback
    {
        internal static async Task PlayAsync(PlaybackAudio audio, int volume, Task stop, Func<bool> isCurrent,
            Action playbackStarted, Action playbackEnded, Action<Action> registerStop)
        {
            if (!isCurrent())
                return;
            string path = Path.Combine(Path.GetTempPath(), "VoiceMystery-playback-" + Guid.NewGuid().ToString("N")
                + (audio.IsMp3 ? ".mp3" : ".wav"));
            bool ownsFile = false;
            var player = new MediaPlayer { Volume = volume / 100.0 };
            bool playerClosed = false;
            bool isPlaying = false;
            Action endPlayback = () =>
            {
                if (!isPlaying)
                    return;
                isPlaying = false;
                playbackEnded();
            };
            Action closePlayer = () =>
            {
                if (!playerClosed)
                {
                    player.Close();
                    playerClosed = true;
                }
                endPlayback();
            };
            registerStop(closePlayer);
            ExceptionDispatchInfo failure = null;
            var finished = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            try
            {
                using (var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    ownsFile = true;
                    stream.Write(audio.Data, 0, audio.Data.Length);
                }
                player.MediaOpened += (sender, args) =>
                {
                    if (!isCurrent())
                    {
                        finished.TrySetResult(false);
                        return;
                    }
                    try
                    {
                        player.Play();
                        isPlaying = true;
                        playbackStarted();
                    }
                    catch (InvalidOperationException)
                    {
                        finished.TrySetResult(false);
                    }
                };
                Action<bool> finishPlayback = succeeded =>
                {
                    endPlayback();
                    finished.TrySetResult(succeeded);
                };
                player.MediaEnded += (sender, args) => finishPlayback(true);
                player.MediaFailed += (sender, args) => finishPlayback(false);
                if (isCurrent())
                {
                    player.Open(new Uri(path));
                    using (var timeout = new CancellationTokenSource())
                    {
                        Task completed = await Task.WhenAny(finished.Task, stop, Task.Delay(35000, timeout.Token));
                        timeout.Cancel();
                        if (completed != stop && (completed != finished.Task || !await finished.Task))
                            throw new InvalidOperationException("Audio playback failed.");
                    }
                }
            }
            catch (Exception error)
            {
                failure = ExceptionDispatchInfo.Capture(error);
            }
            registerStop(null);
            closePlayer();
            if (ownsFile)
                await DeleteAsync(path);
            if (failure != null)
                failure.Throw();
        }

        private static async Task DeleteAsync(string path)
        {
            for (int attempt = 1; ; attempt++)
            {
                try
                {
                    File.Delete(path);
                    return;
                }
                catch (IOException error)
                {
                    int code = error.HResult & 0xffff;
                    if (attempt == 8 || (code != 32 && code != 33))
                        throw;
                }
                await Task.Delay(100);
            }
        }
    }
}
