param(
    [string]$Title,
    [string]$Message
)

$ErrorActionPreference = 'Stop'
try {
    $manager = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
    $template = [Windows.UI.Notifications.ToastTemplateType, Windows.UI.Notifications, ContentType = WindowsRuntime]
    $toastType = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]

    $xml = $manager::GetTemplateContent($template::ToastText02)
    $text = $xml.GetElementsByTagName('text')
    [void]$text.Item(0).AppendChild($xml.CreateTextNode($Title))
    [void]$text.Item(1).AppendChild($xml.CreateTextNode($Message.Trim()))

    $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
    $manager::CreateToastNotifier($appId).Show($toastType::new($xml))
} catch {}
