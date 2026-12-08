from datetime import date
from argparse import ArgumentParser

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.server.mcpserver.exceptions import ToolError

from . import eljur

mcp = MCPServer("eljur-demo")

@mcp.tool()
def get_homework(current_week_only: bool) -> list[str]:
    """
    Get homework.
    If current_week_only == True, then only for current_week.
    otherwise, homework is given for current and next week.
    """

    try:
        return eljur.get_homework(current_week_only)
    except eljur.InvalidCredentialsError as exc:
        raise ToolError(str(exc)) from exc

@mcp.tool()
def get_marks() -> list[eljur.SubjectMarks]:
    """
    Get all marks for all subjects.
    """

    try:
        return eljur.get_marks()
    except eljur.InvalidCredentialsError as exc:
        raise ToolError(str(exc)) from exc

if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="streamable-http",
    )
    args = parser.parse_args()

    if args.transport == 'stdio':
        mcp.run(transport='stdio')
    else:
        try:
            from .local_config import HOST, PORT
        except ModuleNotFoundError as error:
            if error.name != f"{__package__}.local_config":
                raise
            HOST = "127.0.0.1"
            PORT = 8000

        mcp.run(
            transport="streamable-http",
            host=HOST,
            port=PORT,
            transport_security=TransportSecuritySettings(
                allowed_hosts=[f"{HOST}:{PORT}"],
            ),
        )
