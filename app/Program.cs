using System;
using System.Globalization;
using System.Threading;
using System.Windows;
using System.Windows.Markup;

namespace VoiceMystery
{
    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            CultureInfo japanese = CultureInfo.GetCultureInfo("ja-JP");
            Thread.CurrentThread.CurrentUICulture = japanese;
            FrameworkElement.LanguageProperty.OverrideMetadata(typeof(FrameworkElement),
                new FrameworkPropertyMetadata(XmlLanguage.GetLanguage(japanese.IetfLanguageTag)));
            var application = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
            application.Run(new MainWindow());
        }
    }
}
