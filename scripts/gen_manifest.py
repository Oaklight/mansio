"""Reproducible generator for manifest - see results/manifest.json"""
import json, hashlib, pathlib, tempfile, random
from mansio_v1.scheduler import FlockQueue, BipartiteScheduler, AgentSpec, Task
seed=42
random.seed(seed)
tmp=pathlib.Path(tempfile.mkdtemp())
q=FlockQueue(tmp/'queue')
for proj in ['P1','P2','P3']:
    for i,stage in enumerate(['stage0','stage1','stage2']):
        q.add(Task(id=f'{proj}-{stage}', project_id=proj, title=f'{proj} {stage}', payload={'stage':stage}, requires=[f'{proj}-stage{i-1}'] if i>0 else []))
specs=[AgentSpec('A',['P1','P2'], lambda t: f'done-{t.id}'), AgentSpec('B',['P1','P3'], lambda t: f'done-{t.id}'), AgentSpec('C',['P1'], lambda t: f'done-{t.id}'), AgentSpec('D',['P1','P3'], lambda t: f'done-{t.id}'), AgentSpec('E',['P2'], lambda t: f'done-{t.id}'), AgentSpec('F',['P2'], lambda t: f'done-{t.id}'), AgentSpec('G',['P2','P3'], lambda t: f'done-{t.id}'), AgentSpec('H',['P3'], lambda t: f'done-{t.id}')]
res=BipartiteScheduler(q,specs).run(timeout_s=3)
print(json.dumps([r.task_id for r in res], indent=2))
