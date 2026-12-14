#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)/results/tas_upf_deadline_campaign_v1"
python3 - "$ROOT" <<'PY'
from pathlib import Path
import json, sys
root=Path(sys.argv[1])
planned={"e2e_reference":20,"deadline_hyperperiod":40,"deadline_load":80,"deadline_traffic":30,"deadline_scalability":60}
found={}
for p in root.glob('*/state.json'):
    try: s=json.loads(p.read_text())
    except: continue
    n=s.get('campaign')
    if n in planned: found[n]=s
print('\n=== DEADLINE CAMPAIGN STATUS ===\n')
done=failed=0
for name,total in planned.items():
    s=found.get(name,{})
    d=int(s.get('completed',0) or 0); f=int(s.get('failed',0) or 0); st=s.get('status','not-started')
    done+=d; failed+=f
    print(f'{name:24s} {d:3d}/{total:<3d} {100*d/total:6.1f}% failed={f:<2d} {st}')
print(f'\nTOTAL: {done}/230 ({100*done/230:.1f}%)  FAILED={failed}')
PY
