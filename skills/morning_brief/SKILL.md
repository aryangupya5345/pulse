---
name: morning_brief
description: Quick Siri-style laptop health and daily brief
triggers:
  - morning brief
  - daily brief
  - start my day
---
When the user asks for a morning or daily brief:
1. Call `sys_info` to check battery, free RAM, and disk space.
2. Call `web_search` once for today's top tech/India headlines.
3. Reply in 2–3 ultra-short sentences covering PC status and top headline.
