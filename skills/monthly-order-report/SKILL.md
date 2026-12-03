name: monthly-order-report
description: Produce and validate a monthly order count and totals grouped by currency, using sandboxed Python.

Ask which month if missing. Load meridian monthly_orders using search_tools, then
call it for YYYY-MM. Its evidence_file is inside /work. Run this script ONLY using
execute_code (no host shell):

import sys, runpy
sys.argv = ['report.py', 'evidence/ACTUAL_RETURNED_FILENAME.json']
runpy.run_path('skills/monthly-order-report/report.py', run_name='__main__')

Use the returned evidence filename, not the placeholder. The script writes
report.json from the recorded orders using Decimal. Keep currencies separate.
Call verify_task; it runs scripts/verify.py in a fresh isolated container against
the saved evidence, and compares counts and currency totals with report.json.
Report what was actually validated. No code runs on the host.
