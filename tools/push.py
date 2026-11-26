"""Create the private GitHub repo lexifina/<name> if missing and push a built repo's main in chunks
(fast-forward only; never force).

  python push.py <repo dir> <name> [--chunk 20000]"""
import argparse
import subprocess
import sys

ap = argparse.ArgumentParser()
ap.add_argument('dir'), ap.add_argument('name')
ap.add_argument('--chunk', type=int, default=20000)
a = ap.parse_args()
full = f'lexifina/{a.name}'
if subprocess.run(['gh', 'repo', 'view', full], capture_output=True).returncode:
    subprocess.run(['gh', 'repo', 'create', full, '--private', '--description',
                    'Hungarian case law as a git history: one commit per decision, dated the day given'], check=True)
g = ['git', '-C', a.dir]
subprocess.run(g + ['remote', 'remove', 'origin'], capture_output=True)
subprocess.run(g + ['remote', 'add', 'origin', f'git@github.com:{full}.git'], check=True)
revs = subprocess.run(g + ['rev-list', '--reverse', 'main'], capture_output=True, text=True, check=True).stdout.split()
remote = subprocess.run(g + ['ls-remote', 'origin', 'refs/heads/main'], capture_output=True, text=True).stdout.split()
start = revs.index(remote[0]) + 1 if remote and remote[0] in revs else 0
if remote and remote[0] not in revs:
    sys.exit(f'remote main {remote[0]} is not in the local history: refusing (no force pushes)')
points = list(range(start + a.chunk - 1, len(revs) - 1, a.chunk)) + [len(revs) - 1]
for i in points:
    if i < start:
        continue
    r = subprocess.run(g + ['push', '-q', 'origin', f'{revs[i]}:refs/heads/main'])
    if r.returncode:
        sys.exit(f'push failed at commit {i + 1}/{len(revs)}')
    print(f'pushed {i + 1}/{len(revs)}', flush=True)
