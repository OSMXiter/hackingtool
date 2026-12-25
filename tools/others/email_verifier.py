from core import HackingTool, HackingToolsCollection, console

from rich.panel import Panel
from rich.prompt import Prompt
import webbrowser


class KnockMail(HackingTool):
    TITLE = "Knockmail"
    DESCRIPTION = "KnockMail Tool Verify If Email Exists"
    INSTALL_COMMANDS = [
        "git clone https://github.com/heywoodlh/KnockMail.git",
        "cd KnockMail;sudo pip3 install -r requirements.txt"
    ]
    RUN_COMMANDS = ["cd KnockMail;python3 knockmail.py"]
    PROJECT_URL = "https://github.com/heywoodlh/KnockMail"


class EmailAccountPrivacyAudit(HackingTool):
    TITLE = "Email Account Privacy & Security Audit"
    ICON = "📧"
    DESCRIPTION = (
        "Open official Gmail/Outlook/iCloud account security and privacy "
        "controls for the email owner. This does not enumerate or infer "
        "connections to other services."
    )
    INSTALL_COMMANDS = []
    RUN_COMMANDS = []
    PROJECT_URL = "https://haveibeenpwned.com/"

    def __init__(self):
        super().__init__(
            [("Start Privacy/Security Audit", self.audit)],
            installable=False,
            runnable=False,
        )

    def audit(self):
        email = Prompt.ask("Enter an email address you own").strip()
        if "@" not in email:
            console.print("[error]Enter a valid email address.[/error]")
            return

        domain = email.rsplit("@", 1)[-1].lower()
        if domain in ("gmail.com", "googlemail.com"):
            urls = [
                "https://myaccount.google.com/security-checkup",
                "https://myaccount.google.com/connections",
                "https://myaccount.google.com/privacycheckup",
            ]
        elif domain in ("hotmail.com", "hotmail.co.uk", "outlook.com", "live.com", "msn.com"):
            urls = [
                "https://account.microsoft.com/security",
                "https://account.microsoft.com/privacy",
                "https://account.microsoft.com/privacy/app-access",
            ]
        elif domain in ("icloud.com", "me.com", "mac.com"):
            urls = [
                "https://appleid.apple.com/account/manage",
                "https://privacy.apple.com/",
                "https://support.apple.com/guide/icloud/icloud-passwords-security-mmafd3f12ccf/",
            ]
        else:
            urls = [
                "https://haveibeenpwned.com/",
                "https://www.google.com/",
            ]
            console.print(
                "[warning]Provider-specific controls are not known for this domain; "
                "use the provider's official security/privacy portal.[/warning]"
            )

        console.print(
            "[dim]Review third-party access, active sessions, recovery options, "
            "and account connections in the signed-in official portals.[/dim]"
        )
        for url in urls:
            webbrowser.open_new_tab(url)


class EmailVerifyTools(HackingToolsCollection):
    TITLE = "Email Verify tools"
    TOOLS = [KnockMail(), EmailAccountPrivacyAudit()]

if __name__ == "__main__":
    tools = EmailVerifyTools()
    tools.show_options()
