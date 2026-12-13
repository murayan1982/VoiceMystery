using System;
using System.IO;
using VoiceMystery;

internal static class AudioSettingsTests
{
    private static void Verify(AudioSettings settings, int volume, bool autoRead)
    {
        if (settings.Volume != volume || settings.AutoRead != autoRead)
            throw new InvalidOperationException("Unexpected audio preferences.");
    }

    internal static void Main()
    {
        string folder = Path.Combine(Path.GetTempPath(), "VoiceMystery-audio-test-" + Guid.NewGuid().ToString("N"));
        string path = Path.Combine(folder, "audio-settings.txt");
        try
        {
            Verify(AudioSettings.Load(path), 100, false);
            foreach (int volume in new[] { 0, 43, 100 })
            {
                if (!new AudioSettings(volume, true).Save(path))
                    throw new InvalidOperationException("Failed to save audio preferences.");
                Verify(AudioSettings.Load(path), volume, true);
            }
            foreach (string corrupt in new[] { "1\n101\n0\n", "1\n43\n2\n", "1\n43\n1\nextra\n", "2\n43\n0\n" })
            {
                File.WriteAllText(path, corrupt);
                Verify(AudioSettings.Load(path), 100, false);
            }
            Console.WriteLine("Audio settings defaults, persistence and corruption: 8 cases passed");
        }
        finally
        {
            if (File.Exists(path))
                File.Delete(path);
            if (Directory.Exists(folder))
                Directory.Delete(folder);
        }
    }
}
