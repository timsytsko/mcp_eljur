from datetime import date

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

mcp = MCPServer("eljur-demo")

HOST = "127.0.0.1"
PORT = 8000

DEMO_HOMEWORK = {
    date(2026, 9, 1): [
        "Математика — решить задачи 1–3.",
        "Русский язык — выполнить упражнение 5.",
    ],
}


@mcp.tool()
def get_homework(day: date) -> list[str]:
    """Get homewrok for date in YYYY-MM-DD format."""
    return DEMO_HOMEWORK.get(day, [])

if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host=HOST,
        port=PORT,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[f"{HOST}:{PORT}"],
        ),
    )
