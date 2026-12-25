from core import HackingTool, HackingToolsCollection, console

from rich.panel import Panel
from rich.prompt import Prompt
from rich import box
import webbrowser


class MDK4(HackingTool):
    TITLE = "MDK4 - Wireless Test Toolkit"
    ICON = "📡"
    DESCRIPTION = "Wireless testing toolkit for authorized lab and assessment use."
    SUPPORTED_OS = ["linux"]
    REQUIRES_WIFI = True
    INSTALL_COMMANDS = ["sudo apt-get update && sudo apt-get install -y mdk4"]
    RUN_COMMANDS = ["sudo mdk4 --help"]
    PROJECT_URL = "https://github.com/aircrack-ng/mdk4"


class KawaiiDeauther(HackingTool):
    TITLE = "KawaiiDeauther"
    DESCRIPTION = "Kawaii Deauther is a pentest toolkit whose goal is to perform \n " \
                  "jam on WiFi clients/routers and spam many fake AP for testing purposes."
    SUPPORTED_OS = ["linux"]
    REQUIRES_WIFI = True
    INSTALL_COMMANDS = [
        "git clone https://github.com/drau6/KawaiiDeauther.git",
        "cd KawaiiDeauther;sudo bash install.sh"
    ]
    RUN_COMMANDS = ["cd KawaiiDeauther;sudo bash KawaiiDeauther.sh"]
    PROJECT_URL = "https://github.com/drau6/KawaiiDeauther"


class Wondershaper(HackingTool):
    TITLE = "WonderShaper - Authorized LAN QoS"
    ICON = "📶"
    DESCRIPTION = (
        "Shape bandwidth on a controlled router or Linux gateway; "
        "use only on networks you own or administer."
    )
    SUPPORTED_OS = ["linux"]
    REQUIRES_ROOT = True
    INSTALL_COMMANDS = [
        "sudo apt-get update",
        "sudo apt-get install -y wondershaper || "
        "(git clone --depth 1 https://github.com/magnific0/wondershaper.git && "
        "cd wondershaper && sudo make install)",
    ]
    RUN_COMMANDS = ["sudo wondershaper -h"]
    PROJECT_URL = "https://github.com/magnific0/wondershaper"


class RouterClientControl(HackingTool):
    TITLE = "Wi-Fi Block / Client Control (Own Router)"
    ICON = "🛡️"
    DESCRIPTION = (
        "Open the administration page of a router you own or administer so "
        "you can use its official connected-device/block controls. This does "
        "not deauthenticate or jam other users."
    )
    SUPPORTED_OS = ["linux", "macos"]
    INSTALL_COMMANDS = []
    RUN_COMMANDS = []
    PROJECT_URL = "https://192.168.1.1/"

    def __init__(self):
        super().__init__(
            [("Open Router Admin", self.open_admin)],
            installable=False,
            runnable=False,
        )

    def open_admin(self):
        address = Prompt.ask(
            "Router admin URL",
            default="http://192.168.1.1",
        ).strip()
        if not address.startswith(("http://", "https://")):
            address = "http://" + address
        webbrowser.open_new_tab(address)
        console.print(
            "[dim]Use the router's Connected Devices or Access Control page "
            "and only block devices on networks you are authorized to manage.[/dim]"
        )


class WifiJammingTools(HackingToolsCollection):
    TITLE = "Wi-Fi Block / Traffic Control"
    TOOLS = [
        RouterClientControl(),
        Wondershaper(),
    ]

if __name__ == "__main__":
    tools = WifiJammingTools()
    tools.show_options()
