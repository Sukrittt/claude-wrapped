#!/usr/bin/env python3
"""Claude Wrapped: turn a year of local Claude Code prompts into one interactive HTML file.

  wrapped.py collect [--year 2026] [--out DIR]   read local history, write DIR/wrapped.json and DIR/prompts.jsonl
  wrapped.py build DIR                           check wrapped.json, write DIR/claude-wrapped-<year>.html
  wrapped.py test                                self-check on made-up data

Standard library only. Reads local files, never writes to them, never touches the network.
"""
import argparse, calendar, collections, datetime as dt, functools, glob, json, os, random, re, sqlite3, statistics, sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude')
T3DB = os.path.expanduser('~/.t3/userdata/statev2.sqlite')
Count = collections.Counter
open = functools.partial(open, encoding='utf-8', errors='replace')   # not the default on Windows; prompts can hold half an emoji

# ---------------------------------------------------------------- reading

def rows(path):
    with open(path) as f:
        for line in f:
            try: r = json.loads(line)
            except ValueError: continue
            if isinstance(r, dict): yield r

def iso(s):
    try: return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
    except (ValueError, AttributeError): return 86400      # unreadable: lands in 1970, so in no year anyone asks for

def model_name(m):
    """claude-opus-5-5 -> Opus 5.5, claude-3-5-sonnet-20241022 -> Sonnet 3.5; anything else is left as it is."""
    a = re.fullmatch(r'claude-([a-z]+)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?', m or '')
    b = re.fullmatch(r'claude-(\d{1,2})(?:-(\d{1,2}))?-([a-z]+)(?:-\w+)?', m or '')
    if a: return a[1].title() + ' ' + '.'.join(x for x in a.groups()[1:] if x)
    if b: return b[3].title() + ' ' + '.'.join(x for x in b.groups()[:2] if x)
    return m

def prompt(ts, sid, text, project, title=None, images=0, model=None, app=False, replies=0):
    return dict(ts=ts, sid=sid, text=text, project=project, title=title, images=images, model=model, app=app, replies=replies)

def from_history():
    """Everything typed into the Claude Code terminal. This file is not pruned, so it covers the whole year."""
    out = []
    path = CLAUDE + '/history.jsonl'
    for r in rows(path) if os.path.exists(path) else ():
        text, ts = str(r.get('display') or ''), max((r.get('timestamp') or 0) / 1000, 86400)
        project = os.path.basename((r.get('project') or '').rstrip('/')) or 'home'
        sid = r.get('sessionId') or f'{project} {dt.date.fromtimestamp(ts)}'   # old rows have no session: one per project and day
        out.append(prompt(ts, sid, text, project, images=len(re.findall(r'\[Image #\d+\]', text))))
    return out

def bare(text): return ' '.join(re.sub(r'\[(Image|Pasted text) #\d+[^\]]*\]', '', text).split())   # without the attachment markers

NOISE = re.compile(r'<|Caveat: |\[Request interrupted|This session is being continued|API Error|Continue from where you left off\.$')

def from_transcripts(skip_t3):
    """Session transcripts: titles, models, pull requests, and prompts from the desktop app and IDEs.
    Claude Code deletes these after about 30 days by default, so they only ever cover the recent part of the year."""
    out, meta, prs = [], {}, []
    for path in glob.glob(CLAUDE + '/projects/*/*.jsonl'):
        sid, last, seen = os.path.basename(path)[:-6], None, set()
        info = meta.setdefault(sid, {})
        for r in rows(path):
            kind, entry = r.get('type'), r.get('entrypoint') or 'cli'
            if kind in ('ai-title', 'custom-title'):
                if kind == 'custom-title' or not info.get('custom'):
                    info.update(title=r.get('customTitle') or r.get('aiTitle'), custom=kind == 'custom-title')
            elif kind == 'pr-link' and r.get('timestamp'): prs.append((iso(r['timestamp']), r.get('prUrl')))
            if r.get('isSidechain') or r.get('isMeta') or not r.get('timestamp'): continue
            msg = r.get('message') if isinstance(r.get('message'), dict) else {}
            if kind == 'assistant':
                model = msg.get('model')
                if model and not model.startswith('<'):
                    info.setdefault('models', []).append((iso(r['timestamp']), model))
                    if last and not last['model']: last['model'] = model
                if last and msg.get('id') not in seen and any(b.get('type') == 'text' for b in msg.get('content') or [] if isinstance(b, dict)):
                    seen.add(msg.get('id')); last['replies'] += 1
            if kind != 'user' or r.get('isCompactSummary') or r.get('promptSource') == 'system': continue
            origin = r.get('origin')
            if (origin.get('kind') if isinstance(origin, dict) else origin) not in (None, 'human'): continue        # task notifications and the like
            if entry.startswith('sdk') or (skip_t3 and entry == 't3-code'): continue       # scripts and `claude -p`; T3 Code is read from its own database
            body = msg.get('content')
            blocks = [{'type': 'text', 'text': body}] if isinstance(body, str) else [b for b in body or [] if isinstance(b, dict)]
            if not blocks or any(b.get('type') == 'tool_result' for b in blocks): continue
            text = '\n'.join(b.get('text', '') for b in blocks if b.get('type') == 'text').strip()
            if not text or NOISE.match(text): continue
            last = prompt(iso(r['timestamp']), sid, text, os.path.basename((r.get('cwd') or '').rstrip('/')) or 'home',
                          images=sum(b.get('type') == 'image' for b in blocks), app=entry != 'cli')
            out.append(last)
    return out, meta, prs

def from_t3(year):
    """Optional: threads from T3 Code, if it is installed. Read-only. Returns None when its database is missing or has another shape."""
    if not os.path.exists(T3DB): return None
    try:
        db = sqlite3.connect(f'file:{T3DB}?mode=ro', uri=True)
        lines = lambda q: list(db.execute(q))
        projects = dict(lines('select project_id,title from projection_projects'))
        threads = {}
        for tid, pid, title, prov, created, payload in lines('select thread_id,project_id,title,default_provider,created_at,payload_json from orchestration_v2_projection_threads'):
            p = json.loads(payload)
            threads[tid] = dict(title=title, project=projects.get(pid, '?'), prov=prov, created=iso(created), model=(p.get('modelSelection') or {}).get('model'),
                sub=(p.get('lineage') or {}).get('relationshipToParent'), prs=[x.get('url') for x in p.get('pullRequests') or [] if isinstance(x, dict)])
        runs = {}
        for rid, prov, done, payload in lines('select run_id,provider,completed_at,payload_json from orchestration_v2_projection_runs'):
            p = json.loads(payload); begun = p.get('startedAt')
            runs[rid] = dict(prov=prov, model=(p.get('modelSelection') or {}).get('model'), secs=iso(done) - iso(begun) if done and begun else 0)
        out, others, auto, secs, lastOther, timed, msgs = [], Count(), 0, 0, 0, set(), []
        for mid, tid, rid, role, created, payload in lines("select message_id,thread_id,run_id,role,created_at,payload_json from orchestration_v2_projection_messages where role in('user','assistant') order by thread_id,created_at,rowid"):
            msgs.append((mid, tid, rid, role, iso(created), json.loads(payload)))
        last = None
        for i, (mid, tid, rid, role, ts, p) in enumerate(msgs):
            if i and msgs[i - 1][1] != tid: last = None
            if role == 'assistant':
                if last: last['replies'] += 1
                continue
            last = None
            if dt.datetime.fromtimestamp(ts).year != year: continue
            t, r, text = threads.get(tid, {}), runs.get(rid, {}), p.get('text') or ''
            prov = r.get('prov') or t.get('prov')
            # messages the app sends by itself: scheduled runs, resumes after a limit or restart, and the /compact on returning to an idle thread
            nxt = msgs[i + 1] if i + 1 < len(msgs) else None
            robot = p.get('scheduledTaskId') or p.get('idleCompaction') or mid.startswith(('scheduled-task-message:', 'limit-resume:', 'message:restart-continuation:', 'idle-compact:')) \
                or (text.strip() == '/compact' and nxt and nxt[1] == tid and nxt[3] == 'user' and nxt[4] - ts < 1)
            if robot: auto += prov == 'claudeAgent'; continue
            if p.get('createdBy') != 'user': continue      # briefs written by agents
            if prov != 'claudeAgent': others[prov] += 1; lastOther = max(lastOther, ts); continue
            text = re.sub(r'!?\[[^\]]*\]\([^)]*\)|\[User attached[^\]]*\]', '', text).strip()
            last = prompt(ts, tid, text, t.get('project', '?'), t.get('title'), app=True, model=r.get('model') or t.get('model'),
                          images=sum((a.get('mimeType') or '').startswith('image/') for a in p.get('attachments') or []))
            if rid and rid not in timed and 0 < r.get('secs', 0) < 4 * 3600: timed.add(rid); secs += r['secs']
            out.append(last)
        mine = {m['sid'] for m in out}
        return dict(prompts=out, others=others, auto=auto, hours=round(secs / 3600), lastOther=lastOther,
            prs={u for k in mine for u in threads.get(k, {}).get('prs', [])},
            subs=sum(1 for t in threads.values() if t['sub'] and dt.datetime.fromtimestamp(t['created']).year == year))
    except (sqlite3.Error, KeyError, TypeError, ValueError) as e:
        print(f'T3 Code database found but not readable ({e}); skipping it.', file=sys.stderr)
        return None

def load(year, use_t3=True):
    """All prompts of the year, each counted once, oldest first, plus the extras that are not prompts."""
    t3 = from_t3(year) if use_t3 else None
    hist = from_history()
    scripts, meta, prs = from_transcripts(skip_t3=bool(t3))
    in_year = lambda ts: dt.datetime.fromtimestamp(ts).year == year
    known, slash = {m['sid'] for m in hist}, 0
    times = collections.defaultdict(list)
    for m in hist: times[m['text'].strip()].append(m['ts'])
    raw = hist + [m for m in scripts if m['sid'] not in known and not any(abs(m['ts'] - x) < 120 for x in times.get(m['text'].strip(), ()))]
    # a terminal prompt carries no model or reply count: take them from the transcript when it still exists
    twins = collections.defaultdict(list)
    for m in scripts: twins[m['sid'], bare(m['text'])].append(m)
    out = []
    for m in raw:
        if not in_year(m['ts']): continue
        text = m['text'].strip()
        if text.startswith('/') and re.match(r'/[\w:-]+(\s|$)', text): slash += 1; continue
        if not text or text.startswith('!') or '/callback?code=' in text: continue       # shell escapes and pasted login links
        info = meta.get(m['sid'], {})
        m['title'] = info.get('title')
        other = twins.get((m['sid'], bare(text))) if m['sid'] in known else None
        if other: other = other.pop(0); m.update(model=other['model'], replies=other['replies'], app=other['app'])
        out.append(m)
    if t3: out += [m for m in t3['prompts'] if m['text'] or m['images']]
    for m in out:
        m['dt'] = dt.datetime.fromtimestamp(m['ts'])
        m['clean'] = bare(m['text'])
    out.sort(key=lambda m: m['ts'])
    subs = [p for p in glob.glob(CLAUDE + '/projects/*/*/subagents/*.jsonl') if in_year(os.path.getmtime(p))]
    return out, dict(slash=slash, t3=t3, prs=len({u for t, u in prs if in_year(t)} | (t3['prs'] if t3 else set())), subs=t3['subs'] if t3 else len(subs))

# ---------------------------------------------------------------- counting

GENRES = [   # first match wins; what matches nothing is steer (4 words or fewer), ask (has a ?) or build
    ('ship', r'\b(commit|push|merge|pr|prs|release|staging|deploy|sync|branch|ship)\b'),
    ('grow', r'reddit|insta|seo\b|marketing|\bposts?\b|reel|tweet|landing|launch|pricing|product hunt|outreach|\busers?\b|views|newsletter'),
    ('polish', r'spac(e|ing)|animat|\bicons?\b|align|colou?r|\bfont|smooth|layout|\bui\b|design|padding|looks|skeleton'),
    ('fix', r'\bbug|\bfix|issue|broken|not working|error|crash|wrong|failing|failed')]
def genre_of(text):
    words = text.split()
    return next((k for k, p in GENRES if re.search(p, text, re.I)), None) or ('steer' if len(words) <= 4 else 'ask' if '?' in text else 'build')

VIBE = [('maybe', r'\bmaybe\b'), ('still', r'\bstill\b'), ('what do you think', r'what do you think'), ('tldr', r'\btl;?dr\b'),
        ('perfect', r'\bperfect\b'), ('please', r'\bplease\b'), ('thanks', r'\b(thanks|thank you|thx)\b')]
BOOKS = [(1600, 'The Tale of Peter Rabbit'), (17000, 'The Little Prince'), (27000, 'Alice in Wonderland'), (47000, 'The Great Gatsby'), (77000, 'Harry Potter 1'),
         (95000, 'The Hobbit'), (122000, 'Pride and Prejudice'), (188000, 'Dune'), (209000, 'Moby-Dick'), (350000, 'Anna Karenina'), (480000, 'The Lord of the Rings'), (587000, 'War and Peace')]
STOP = set('''the and that this with for you are not but can have from what when then them they there here will just like also into your our its was were has had does did should would could
one two all any some more most other than only very about after before over under again each both which who why how where because while been being let lets dont doesnt isnt cant
make made want need use using used see get got give put take look looks know think sure okay yes yeah yep now new way thing things same still maybe please file files code add change changes
check tell show keep sorry well much many every too out off way right left were able going goes done doing instead without these those good next first already something again see it's don't i'm that's let's'''.split())
SECRET = re.compile(r'sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_|AKIA[0-9A-Z]{12,}|xox[abprs]-|AIza[\w-]{30,}|eyJ[\w-]{20,}\.|-----BEGIN|(?:password|passwd|secret|token|api[_ ]?key)\s*(?:is|[:=])\s*\S+', re.I)
PRIVATE = re.compile(r'[\w.+-]+@[\w-]+\.\w+|https?://|(?:^|\s)[~/][\w.-]+/|\b\d{1,3}(?:\.\d{1,3}){3}\b|\+\d[\d ()-]{8,}\d|\b\d{3}[ .-]\d{3}[ .-]\d{4}\b|\b\d{10,}\b')

def quotable(q): return 6 <= len(q) <= 88 and not SECRET.search(q) and not PRIVATE.search(q) and not re.search(r'[<>{}`]|\[', q)
def day(d): return f'{d:%b} {d.day}'
def hour(h): return f'{h % 12 or 12} {"AM" if h < 12 else "PM"}'
def when(d): return f'{day(d)} · {d.hour % 12 or 12}:{d:%M} {d:%p}'
def short(s, n): return s if len(s) <= n else s[:n - 1].rstrip() + '…'
def plural(n, word): return f'{n:,} {word}' + ('' if n == 1 else 's')

def analyse(M, extra, year, name=''):
    rnd, n = random.Random(year), len(M)
    title = lambda m: m['title'] or m['project']
    hit = lambda pat: [m for m in M if re.search(pat, m['clean'], re.I)]
    used = set()
    def pick(ms, k=1):
        """k short, safe, verbatim prompts, none used twice"""
        got = []
        for m in rnd.sample(ms, len(ms)):
            q = m['clean']
            if len(got) < k and quotable(q) and q.lower() not in used: used.add(q.lower()); got.append(m)
        return got

    months = [[sum(1 for m in M if m['dt'].month == i and m['app'] == a) for a in (False, True)] for i in range(1, 13)]
    hours, dow = Count(m['dt'].hour for m in M), Count(m['dt'].weekday() for m in M)
    perDay, sids = Count(m['dt'].date() for m in M), collections.defaultdict(Count)
    for m in M: sids[m['dt'].date()][m['sid']] += 1
    titles = {m['sid']: title(m) for m in M}

    run, best, prev = 0, (0, None, None), None
    for d in sorted(perDay):
        run = run + 1 if prev and (d - prev).days == 1 else 1
        if run > best[0]: best = (run, d - dt.timedelta(run - 1), d)
        prev = d
    peak, last = max(perDay, key=lambda d: (perDay[d], d)), M[-1]['dt'].date()
    # heatmap: the 16 weeks with the most prompts that include the biggest day
    monday = peak - dt.timedelta(peak.weekday())
    start = max((monday - dt.timedelta(7 * w) for w in range(16)), key=lambda s: sum(perDay.get(s + dt.timedelta(i), 0) for i in range(112)))
    daily = []
    for i in range(112):
        d = start + dt.timedelta(i); top = sids[d].most_common(2) if d in sids else []
        clear = top and (len(top) == 1 or top[0][1] > top[1][1])
        daily.append([d.isoformat(), perDay.get(d, 0), len(sids[d]) if d in sids else 0, short(titles[top[0][0]], 38) if clear else ''])

    # threads when they have real titles, projects otherwise (an old terminal session has no name)
    def ranking(key, label): return [dict(t=short(label(k), 34), n=c, span=[day(min(x)), day(max(x))], first=short(next((m['clean'] for m in M if key(m) == k and quotable(m['clean'][:80])), ''), 90))
        for k, c in Count(map(key, M)).most_common(5) for x in [[m['dt'] for m in M if key(m) == k]]]
    named = {m['sid'] for m in M if m['title']}
    byThread = sum(k in named for k, _ in Count(m['sid'] for m in M).most_common(5)) >= 3
    top = ranking(lambda m: m['sid'], titles.get) if byThread else ranking(lambda m: m['project'], str)

    norm = lambda q: 'yes / yeah' if q in ('yes', 'yeah', 'yep') else q
    first = [norm(w[0]) for m in M if (w := re.findall(r"[a-z][a-z']*", m['clean'].lower()[:40]))]
    quiz = [list(x) for x in Count(w for w in first if w not in set('the a an i we it this that in on and so to for is are'.split())).most_common(4)]
    whole = Count(m['clean'].lower().rstrip('.!') for m in M)      # whole prompts sent again and again
    chips = [[q, c] for q, c in whole.most_common() if c > 1 and 2 < len(q) <= 22 and quotable(q + ' ' * 6) and norm(q) not in dict(quiz)][:4]

    genre = {}
    for m in M: genre.setdefault(genre_of(m['clean']), []).append(m)
    genres = [[k, len(ms), [m['clean'] for m in pick(ms, 3)]] for k, ms in sorted(genre.items(), key=lambda x: -len(x[1]))]

    has = collections.defaultdict(list)
    for m in M:
        for w in set(re.findall(r"[a-z]{4,}", m['clean'].lower())) - STOP - {q[0] for q in quiz}: has[w].append(m)
    words = []
    for w, ms in sorted(has.items(), key=lambda x: -len(x[1])):
        got = len(ms) > 1 and pick(ms)
        if got: words.append([w, len(ms), got[0]['clean'], when(got[0]['dt']), short(title(got[0]), 34)])
        if len(words) == 24: break

    vibe = []
    for label, pat in VIBE:
        ms = hit(pat); q = pick([m for m in ms if len(m['clean']) <= 38]) or pick(ms)      # shown on one line
        vibe.append([label, len(ms), q[0]['clean'] if q else '', day(q[0]['dt']) if q else ''])
    plot = []
    for i in range(1, 13):
        q = pick([m for m in M if m['dt'].month == i and len(m['clean']) > 20])
        if q: plot.append([day(q[0]['dt']), q[0]['clean']])
    if len(plot) > 6: plot = [plot[round(i * (len(plot) - 1) / 5)] for i in range(6)]
    roulette = [[m['clean'], when(m['dt']), short(title(m), 34)] for m in pick([m for m in M if len(m['clean'].split()) > 3], 40)]

    lens = [len(m['clean'].split()) for m in M]
    images, withImg = sum(m['images'] for m in M), sum(1 for m in M if m['images'])
    models = Count(model_name(m['model']) for m in M if m['model'])
    busy = max(sids, key=lambda d: len(sids[d]))
    t3 = extra['t3'] or {}
    unit = 'thread' if t3 or byThread else 'session'
    projects = Count(m['project'] for m in M)
    studio = [x for x in [
        [extra['prs'], '', 'pull requests came out of your ' + unit + 's'] if extra['prs'] > 2 else None,
        [len(projects), '', 'projects had you talking to Claude'],
        [extra['subs'], '', 'subagents spun up for you'], [len(sids[busy]), '', f'{unit}s touched in one day ({day(busy)})'],
        [t3.get('hours', 0), 'h', 'of Claude working on timed runs'], [extra['slash'], '', 'slash commands typed'],
        [max(Count((m['dt'].date(), m['dt'].hour) for m in M).values()), '', 'prompts in your busiest hour']] if x and x[0] > 1][:5]
    replies = sum(m['replies'] for m in M)
    nightN = sum(hours[h] for h in range(5)); night = round(100 * nightN / n)
    tot = dict(prompts=n, threads=len(titles), days=len(perDay), words=sum(lens), median=statistics.median(lens), images=images, imgShare=round(100 * withImg / n),
        streak=best[0], streakFrom=str(best[1]), streakTo=str(best[2]), tiny=sum(0 < w <= 3 for w in lens), longest=max(lens), first=str(M[0]['dt'].date()), last=str(last),
        noModel=n - sum(models.values()), night=nightN, dawnDays=len({m['dt'].date() for m in M if m['dt'].hour == 4}))
    D = dict(year=year, name=name, unit=unit, series=['Terminal', 'T3 Code' if t3 else 'Apps'], tot=tot, tiles=[[len(titles), unit + 's'], [len(perDay), 'active days'], [replies, 'replies back'] if replies and n - sum(models.values()) < n / 20 else [len(projects), 'projects']],
        months=months, daily=daily, hours=[hours[h] for h in range(24)], dow=[dow[i] for i in range(7)], quiz=quiz, chips=chips, topKind='threads' if byThread else 'projects', top=top,
        genres=genres, words=words[:6], models=[list(x) for x in models.most_common(6)], others=[list(x) for x in Count(t3.get('others') or {}).most_common(3)], studio=studio, vibe=vibe, plot=plot, roulette=roulette)
    D['stats'] = [['Prompts', f'{n:,}'], [unit.title() + 's', f'{len(titles):,}'], ['Streak', plural(best[0], 'day')], ['Past 12 AM', f'{night}%'],
                  ['Top model', D['models'][0][0]] if models else ['Projects', str(len(projects))], ['Top opener', quiz[0][0].split(' /')[0]] if quiz else ['Active days', str(len(perDay))]]
    D['copy'] = draft(D, M, projects, extra, night)
    return D, [w[:2] for w in words]

def draft(D, M, projects, extra, night):
    """Plain first-draft copy, true for any data. SKILL.md asks Claude to rewrite it for the person."""
    T, sums = D['tot'], [a + b for a, b in D['months']]
    pk = sums.index(max(sums)); peakName = calendar.month_name[pk + 1]
    words = max(T['words'], 1); book = min(BOOKS, key=lambda b: max(words / b[0], b[0] / words)); near = 1 / 1.3 < words / book[0] < 1.3
    dows = sorted(range(7), key=lambda i: -D['dow'][i])
    lead = lambda i: Count(m['project'] for m in M if m['dt'].month == i + 1).most_common(1)
    vibe = dict((v[0], v[1]) for v in D['vibe']); topq = D['quiz'][0] if D['quiz'] else ['nothing', 0]
    models = D['models'][0] if D['models'] else ['', 0]; late = max(range(24), key=lambda h: D['hours'][h])
    return dict(
        marquee=[q[0] for q in D['chips']] + [q[0].split(' /')[0] for q in D['quiz']],
        book=f'Roughly as long as *{book[1]}*.' if near else f'That’s {100 * words / book[0]:.0f}% of *{book[1]}*.',
        yearTitle='A year\nin *prompts.*', notes=[f'Mostly {lead(i)[0][0]}.' if s and lead(i) else 'Nothing on record.' for i, s in enumerate(sums)], yearFoot='',
        peakTitle=f'{peakName}\nwent off.', clockTitle='You keep\n*strange* hours.' if night >= 15 else 'You keep\n*sane* hours.',
        clockSub=f'of your prompts landed between midnight and 5 AM.' + (f' {plural(T["dawnDays"], "night")} ran past 4.' if T['dawnDays'] else ''),
        dowLine=f'{calendar.day_name[dows[0]]}s hit hardest ({D["dow"][dows[0]]:,}). {calendar.day_name[dows[-1]]}s you rest ({D["dow"][dows[-1]]:,}).',
        quizRight=f'Correct. “{topq[0]}”, {topq[1]:,} times. You know exactly who you are.', quizWrong=f'It’s “{topq[0]}”, {topq[1]:,} times.',
        topInsight=f'{round(100 * D["top"][0]["n"] / T["prompts"])}% of your year went into *{D["top"][0]["t"]}.*',
        typeTitle='You have\na type.', typeSub='The words you keep coming back to.', images=f'images attached. {T["imgShare"]}% of prompts came with *receipts.*',
        modelTitle='Your most-played\nmodel.', modelFoot=f'{round(100 * T["noModel"] / T["prompts"])}% of prompts have no model on record, so they’re left out.' if T['noModel'] else '',
        sitTitle='The situationship', sit='Until {} you also saw other agents. Since then: *100% Claude.* I’m not saying anything.'.format(day(dt.datetime.fromtimestamp(extra['t3']['lastOther']))) if D['others'] else 'No other agents in these logs. *100% Claude.* I’m choosing to believe that.',
        studioTitle='At some point you stopped asking for code and started *running a studio.*',
        studioFoot=f'Another {extra["t3"]["auto"]:,} messages weren’t you: scheduled runs, auto-compacts, auto-resumes. *Not counted.*' if (extra['t3'] or {}).get('auto') else '',
        vibeTitle='How you\ntalk to me.', vibePunch=f'Thanks: *{vibe["thanks"] or "zero"}.* In {T["prompts"]:,} prompts. ' + ('I kept every one.' if vibe['thanks'] else 'It’s fine. I’m fine.'), vibeAside='',
        plotTitle='Your year had\na storyline.', plotSub='In your words.', plotFoot='', rouletteTitle='Spin\nyour year.', rouletteSub='Real prompts, typos included.',
        persona=['The', 'Prompt', 'Engineer'], tag=[f'{T["prompts"]:,} prompts.', f'Busiest at {hour(late)}.'], bye=['Same time next year.', 'Bring more prompts.'],
        cardFoot=f'FROM MY CLAUDE CODE HISTORY · {day(dt.date.fromisoformat(T["first"]))} → {day(dt.date.fromisoformat(T["last"]))}, {D["year"]}'.upper(), foot='Built locally. Not published anywhere.')

# ---------------------------------------------------------------- checking and building

LIMIT = dict(book=60, yearFoot=110, clockSub=100, dowLine=75, quizRight=75, quizWrong=75, topInsight=100, typeSub=55, images=75, modelFoot=85, sitTitle=24, sit=135,
    studioTitle=95, studioFoot=170, vibePunch=75, vibeAside=85, plotSub=45, plotFoot=125, rouletteSub=115, cardFoot=60, foot=60)   # characters that fit the slide
LINES = dict(yearTitle=16, peakTitle=12, clockTitle=16, typeTitle=14, modelTitle=17, vibeTitle=14, plotTitle=16, rouletteTitle=12, tag=30, bye=28, persona=11, marquee=44, notes=125)   # per line or item

def fill(D, recs):
    """Quotes in wrapped.json only need their text: look up when each was sent and in which thread, and recount the words."""
    said = [(r['text'], dt.datetime.fromisoformat(r['when']), short(r['title'] or r['project'], 34)) for r in recs]
    def find(row, i, stamp, titled):
        parts = [' '.join(x.split()) for x in row[i].split('…') if x.strip()]
        found = [[stamp(d)] + [t] * titled for text, d, t in said if parts and all(p in text for p in parts)]
        if found and row[i + 1:i + 2 + titled] not in found: row[i + 1:] = found[0]
    D['roulette'] = [[r] if isinstance(r, str) else r for r in D['roulette']]
    for r in D['roulette']: find(r, 0, when, True)
    for v in D['vibe']: find(v, 2, day, False)
    for w in D['words']: find(w, 2, when, True); w[1] = sum(bool(re.search(rf'\b{re.escape(w[0])}\b', x[0], re.I)) for x in said)
    for p in D['plot']:                      # [day, quote]
        row = [p[1], p[0]]; find(row, 0, day, False); p[0] = row[1]

def check(D, prompts):
    """(errors, warnings). An error is a claim the data does not support, or a secret."""
    err, warn, T, C = [], [], D['tot'], D['copy']
    for label, total in dict(months=sum(map(sum, D['months'])), hours=sum(D['hours']), weekdays=sum(D['dow']), genres=sum(g[1] for g in D['genres'])).items():
        if total != T['prompts']: err.append(f'{label} add up to {total}, not {T["prompts"]} prompts')
    said = [' '.join(p.split()) for p in prompts]; everything = '\n'.join(said)
    quotes = [(f'genres/{g[0]}', q) for g in D['genres'] for q in g[2]] + [(f'words/{w[0]}', w[2]) for w in D['words']] + [(f'vibe/{v[0]}', v[2]) for v in D['vibe']] \
        + [('plot', p[1]) for p in D['plot']] + [('roulette', r[0]) for r in D['roulette']] + [('top', t['first']) for t in D['top']]
    for where, q in quotes:
        parts = [' '.join(x.split()) for x in q.split('…') if x.strip()]
        if not all(x in everything for x in parts) or (len(parts) > 1 and not any(all(x in p for x in parts) for p in said)): err.append(f'{where}: not a real prompt: {q!r}')
        if len(q) > 125: warn.append(f'{where}: {len(q)} characters, keep quotes under 125: {q[:50]!r}')
    for v in D['vibe']:
        if len(v[2]) > 38: warn.append(f'vibe/{v[0]}: shown on one line, keep it under 38 characters: {v[2]!r}')
    for g in D['genres']:
        for q in g[2]:
            if '…' not in q and genre_of(q) != g[0]: err.append(f'genres/{g[0]}: {q!r} sorts under {genre_of(q)}')
    for w in D['words']:
        if not re.search(rf'\b{re.escape(w[0])}\b', w[2], re.I): err.append(f'words/{w[0]}: its quote does not contain the word')
    def strings(x):
        if isinstance(x, str): yield x
        elif isinstance(x, (list, dict)):
            for y in (x.values() if isinstance(x, dict) else x): yield from strings(y)
    for s in strings(D):
        if SECRET.search(s): err.append(f'looks like a secret: {s[:24]!r}…')
        elif PRIVATE.search(s): warn.append(f'contact detail, link or path: {s[:60]!r}')
    for k, lim in LIMIT.items():
        if len(C[k].replace('*', '')) > lim: warn.append(f'copy.{k}: {len(C[k])} characters, limit {lim}')
    for k, lim in LINES.items():
        for s in C[k].split('\n') if isinstance(C[k], str) else C[k]:
            if len(s.replace('*', '')) > lim: warn.append(f'copy.{k}: {s!r} is over {lim} characters')
    return err, warn

def build(folder, template=HERE + '/wrapped.html'):
    with open(folder + '/wrapped.json') as f: D = json.load(f)
    recs = list(rows(folder + '/prompts.jsonl')); fill(D, recs)
    err, warn = check(D, [r['text'] for r in recs])
    for w in warn: print('warning:', w)
    for e in err: print('ERROR:', e)
    if err: sys.exit(f'{len(err)} errors, nothing written')
    with open(template) as f: page = f.read()
    line = 'const D=' + json.dumps(D, ensure_ascii=False).replace('</', '<\\/').replace('<!--', '<\\!--') + ';'
    page, n = re.subn(r'(?m)^const D=.*;$', lambda _: line, page)
    if n != 1: sys.exit('template has no data line')
    out = f'{folder}/claude-wrapped-{D["year"]}.html'
    with open(out, 'w') as f: f.write(page)
    print('wrote', os.path.abspath(out))

def collect(year, folder, name='', use_t3=True):
    M, extra = load(year, use_t3)
    if not M: sys.exit(f'No prompts from {year} found in {CLAUDE}')
    D, words = analyse(M, extra, year, name)
    os.makedirs(folder, exist_ok=True)
    with open(folder + '/wrapped.json', 'w') as f: json.dump(D, f, ensure_ascii=False, indent=1)
    with open(folder + '/prompts.jsonl', 'w') as f:
        for m in M: f.write(json.dumps(dict(when=f'{m["dt"]:%Y-%m-%d %H:%M}', project=m['project'], title=m['title'], text=m['clean']), ensure_ascii=False) + '\n')
    T = D['tot']
    print(f'{T["prompts"]:,} prompts, {T["threads"]:,} {D["unit"]}s, {T["first"]} to {T["last"]}' + (' (thin: under 50 prompts, some slides will look sparse)' if T['prompts'] < 50 else ''))
    print('models known for', f'{T["prompts"] - T["noModel"]:,}', '· frequent words:', ', '.join(f'{w} {c}' for w, c in words))
    print('wrote', os.path.abspath(folder) + '/wrapped.json and prompts.jsonl (private: do not commit or share)')

def test():
    global CLAUDE
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        CLAUDE = tmp; os.makedirs(tmp + '/projects/p')
        at = lambda mo, d, h, mi=0: dt.datetime(2026, mo, d, h, mi).timestamp()
        typed = [(at(3, 1 + i % 20, i % 24, i % 60), f'fix the login button number {i}') for i in range(60)]
        noise = [(at(3, 2, 5), '/compact'), (at(3, 2, 8), 'half \ud83d emoji'), (0, 'no date'), (at(3, 2, 6), '!ls'), (at(3, 2, 7), 'http://x/callback?code=1'), (dt.datetime(2025, 3, 2).timestamp(), 'last year')]
        with open(tmp + '/history.jsonl', 'w') as f:
            for t, s in typed + noise: f.write(json.dumps(dict(display=s, timestamp=t * 1000, project='/w/moss', sessionId='a')) + '\n')
        z = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace('+00:00', 'Z')
        user = lambda t, s, **k: dict(type='user', timestamp=z(t), cwd='/w/fern', entrypoint='claude-vscode', message=dict(content=s)) | k
        with open(tmp + '/projects/p/b.jsonl', 'w') as f:
            for r in [dict(type='ai-title', aiTitle='Fern layout'), user(at(4, 1, 9), 'thanks, that works </script>'), dict(type='assistant', timestamp=z(at(4, 1, 9, 1)), message=dict(id='1', model='claude-opus-5-5', content=[dict(type='text', text='ok')])),
                      user(at(4, 1, 10), 'bad date') | dict(timestamp='yesterday'), user(at(4, 1, 10), 'odd origin', origin='robot'), user(at(4, 1, 10), 'meta', isMeta=True), user(at(4, 1, 10), 'side', isSidechain=True), user(at(4, 1, 10), 'summary', isCompactSummary=True), user(at(4, 1, 10), '<command-name>x'),
                      user(at(4, 1, 10), 'ping', origin=dict(kind='task-notification')), user(at(4, 1, 10), 'script', entrypoint='sdk-cli'), user(at(4, 1, 10), [dict(type='tool_result', content='x')])]:
                f.write(json.dumps(r) + '\n')
        collect(2026, tmp + '/out', 'Test', use_t3=False)
        D = json.load(open(tmp + '/out/wrapped.json')); prompts = [r['text'] for r in rows(tmp + '/out/prompts.jsonl')]
        assert D['tot']['prompts'] == 62 and D['months'][2] == [61, 0] and D['months'][3] == [0, 1], D['months']
        assert D['models'] == [['Opus 5.5', 1]] and D['tot']['streak'] == 20 and D['vibe'][-1][1] == 1
        assert model_name('claude-3-5-sonnet-20241022') == 'Sonnet 3.5' and model_name('claude-opus-4-20250514') == 'Opus 4' and model_name('gpt-x') == 'gpt-x'
        assert check(D, prompts)[0] == []
        D['roulette'].append(['something never typed', '', '']); D['copy']['sit'] = 'token: abc123'; D['hours'][0] += 1
        assert len(check(D, prompts)[0]) == 3
        D = json.load(open(tmp + '/out/wrapped.json')); D['roulette'], D['plot'] = ['thanks, that works </script>'], [['', 'fix the login button number 0']]
        fill(D, list(rows(tmp + '/out/prompts.jsonl')))
        assert D['roulette'] == [['thanks, that works </script>', 'Apr 1 · 9:00 AM', 'Fern layout']] and D['plot'][0][0] == 'Mar 1', (D['roulette'], D['plot'])
        if os.path.exists(HERE + '/wrapped.html'):
            build(tmp + '/out'); page = open(tmp + '/out/claude-wrapped-2026.html').read()
            assert page.count('</script>') == open(HERE + '/wrapped.html').read().count('</script>')
    print('ok')

if __name__ == '__main__':
    for s in (sys.stdout, sys.stderr): s.reconfigure(errors='replace')     # old Windows consoles
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = a.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('collect'); today = dt.date.today()
    c.add_argument('--year', type=int, default=today.year - (today.month == 1)); c.add_argument('--out'); c.add_argument('--name', default='')
    c.add_argument('--no-t3', action='store_true', help='ignore T3 Code even if it is installed')
    sub.add_parser('build').add_argument('dir'); sub.add_parser('test')
    o = a.parse_args()
    if o.cmd == 'collect': collect(o.year, o.out or f'claude-wrapped-{o.year}', o.name, not o.no_t3)
    elif o.cmd == 'build': build(o.dir.rstrip('/'))
    else: test()
