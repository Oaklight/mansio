from pathlib import Path
import tempfile
from collections import Counter
def test_flock_overlap_8x3():
    from mansio_v1.scheduler import FlockQueue, BipartiteScheduler, AgentSpec, Task
    tmp=Path(tempfile.mkdtemp())
    q=FlockQueue(tmp/'queue')
    for proj in ['P1','P2','P3']:
        for i,stage in enumerate(['stage0','stage1','stage2']):
            q.add(Task(id=f'{proj}-{stage}', project_id=proj, title=f'{proj} {stage}', payload={'stage':stage}, requires=[f'{proj}-stage{i-1}'] if i>0 else []))
    specs=[
        AgentSpec('A',['P1','P2'], lambda t: f'done-{t.id}'),
        AgentSpec('B',['P1','P3'], lambda t: f'done-{t.id}'),
        AgentSpec('C',['P1'], lambda t: f'done-{t.id}'),
        AgentSpec('D',['P1','P3'], lambda t: f'done-{t.id}'),
        AgentSpec('E',['P2'], lambda t: f'done-{t.id}'),
        AgentSpec('F',['P2'], lambda t: f'done-{t.id}'),
        AgentSpec('G',['P2','P3'], lambda t: f'done-{t.id}'),
        AgentSpec('H',['P3'], lambda t: f'done-{t.id}'),
    ]
    res=BipartiteScheduler(q,specs).run(timeout_s=3)
    assert len(res)==9
    assert len(set(r.task_id for r in res))==9
    assert all(r.task_id.startswith(r.project_id) for r in res)

def test_isolation_no_cross_project_leak():
    from mansio_v1.scheduler import FlockQueue, BipartiteScheduler, AgentSpec, Task
    tmp=Path(tempfile.mkdtemp())
    q=FlockQueue(tmp/'queue')
    q.add(Task(id='P1-t1', project_id='P1', title='p1 task'))
    # agent only in P2 should not claim P1 task
    specs=[AgentSpec('X',['P2'], lambda t: f'done-{t.id}')]
    res=BipartiteScheduler(q,specs).run(timeout_s=1)
    assert len(res)==0

def test_mailbox_overlap():
    from mansio_v1.scheduler import MailboxQueue, BipartiteScheduler, AgentSpec, Task
    tmp=Path(tempfile.mkdtemp())
    q=MailboxQueue(tmp/'mbox.db')
    for proj in ['P1','P2']:
        q.add(Task(id=f'{proj}-s0', project_id=proj, title=f'{proj} s0'))
    specs=[AgentSpec('A',['P1','P2'], lambda t: f'done-{t.id}'), AgentSpec('B',['P2'], lambda t: f'done-{t.id}')]
    res=BipartiteScheduler(q,specs).run(timeout_s=3)
    assert len(res)==2
