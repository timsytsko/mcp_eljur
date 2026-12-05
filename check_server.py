from mcp_eljur import eljur
import json

eljur.HEADLESS = False

res = eljur.get_homework(False)

print(res)