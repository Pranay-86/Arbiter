import platform
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("notify")
_OS = platform.system()


class NotifyTool(Tool):

    name = "notify"
    description = (
        "Send a desktop notification to the user. "
        "Useful to alert when a long task finishes."
    )
    parameters = {
        "title":   "string — notification title",
        "message": "string — notification body text"
    }

    def execute(self, title: str = "Arbiter", message: str = "") -> dict:
        if not message:
            return {"error": "No message provided."}

        try:
            if _OS == "Windows":
                # Use PowerShell toast notification
                ps = (
                    f'$t = "{title}"; $m = "{message}"\n'
                    '[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null\n'
                    '[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null\n'
                    '$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)\n'
                    '$template.SelectSingleNode("//text[@id=1]").InnerText = $t\n'
                    '$template.SelectSingleNode("//text[@id=2]").InnerText = $m\n'
                    '$toast = [Windows.UI.Notifications.ToastNotification]::new($template)\n'
                    '$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Arbiter")\n'
                    '$notifier.Show($toast)'
                )
                import subprocess
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-Command", ps],
                    capture_output=True, timeout=10
                )

            elif _OS == "Darwin":
                import subprocess
                subprocess.run([
                    "osascript", "-e",
                    f'display notification "{message}" with title "{title}"'
                ], capture_output=True, timeout=10)

            else:
                import subprocess
                subprocess.run(
                    ["notify-send", title, message],
                    capture_output=True, timeout=10
                )

            logger.info("notify: '%s' — '%s'", title, message)
            return {"status": "sent", "title": title, "message": message}

        except Exception as exc:
            logger.error("notify error: %s", exc)
            return {"error": str(exc)}
