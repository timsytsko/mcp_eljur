from mcp_eljur import eljur
import json

eljur.HEADLESS = True

res = eljur.get_homework(False)

print(res)