using System;
using System.Globalization;
using System.IO;
using System.Text;

namespace VoiceMystery
{
    internal sealed class AudioSettings
    {
        internal readonly int Volume;
        internal readonly bool AutoRead;

        internal static string UserPath
        {
            get
            {
                return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "VoiceMystery", "audio-settings.txt");
            }
        }

        internal AudioSettings(int volume, bool autoRead)
        {
            if (volume < 0 || volume > 100)
                throw new ArgumentOutOfRangeException("volume");

            Volume = volume;
            AutoRead = autoRead;
        }

        internal static AudioSettings Load(string path)
        {
            try
            {
                using (var stream = File.OpenRead(path))
                using (var reader = new StreamReader(stream, new UTF8Encoding(false, true)))
                {
                    if (stream.Length <= 64 && reader.ReadLine() == "1")
                    {
                        string volumeText = reader.ReadLine();
                        string autoRead = reader.ReadLine();
                        int volume;
                        if (int.TryParse(volumeText, NumberStyles.None, CultureInfo.InvariantCulture, out volume)
                            && volume >= 0 && volume <= 100 && (autoRead == "0" || autoRead == "1")
                            && reader.EndOfStream)
                            return new AudioSettings(volume, autoRead == "1");
                    }
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            catch (DecoderFallbackException) { }

            return new AudioSettings(100, false);
        }

        internal bool Save(string path)
        {
            string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                string content = "1\n" + Volume.ToString(CultureInfo.InvariantCulture) + "\n"
                    + (AutoRead ? "1\n" : "0\n");
                File.WriteAllText(temporary, content, new UTF8Encoding(false));
                if (File.Exists(path))
                    File.Replace(temporary, path, null);
                else
                    File.Move(temporary, path);
                return true;
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            finally
            {
                try { File.Delete(temporary); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }
}
