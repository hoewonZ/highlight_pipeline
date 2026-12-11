"""Duration-weighted game event and final-preview scoring (game-content-v3).

Assessments are evidence supplied by the editor; this module does not infer
dialogue meaning, boss identity, or the importance of a cutscene from labels.
"""
import math
import copy

MODEL = {
    'id': 'game-content-v3', 'base': 10,
    'weights': {'scene': .35, 'dialogue': .21, 'sound': .14, 'narrative': .30},
    'scene_coefficients': {'death': 1., 'gameplay': .5, 'cutscene': .7,
                           'dialogue': .5, 'game_ui': .2, 'non_game_ui': .1,
                           'unknown': .1, 'loading': 0., 'black': 0.},
    'sound_coefficients': {'combat': 1., 'speech': .5, 'music': .3, 'ambience': .2, 'silence': 0.},
    'sound_method': 'confidence_presence_combinations_v1',
    'sound_policy': 'Confidence gates category presence, not value. Max category value +1 speech/music +1 matched NPC/dialogue, capped at 10. Ambience is fallback; legacy labels stay provisional.',
    'denominator': 'duration of union of ALL input intervals, including low-value and uncovered time',
    'scale': 'All current components and total are in 0..10',
    'unknown_policy': 'Uncovered time contributes zero; coverage and provisional status remain visible. No reweighting.',
    'narrative_values': {'boss_intro': 10., 'key_plot': 10., 'key_boss_dialogue': 10.,
                      'phase_change': 8., 'important_cg': 8., 'meaningful_outcome': 7.,
                      'independent_reaction': 7., 'boss_exchange': 6., 'distinctive_action': 5.,
                      'mechanism_discovery': 7.,
                      'ordinary_exchange': 2., 'necessary_context': 4., 'waiting': 0.},
    'narrative_bonuses': {
        'confirmed_boss_victory': {'role': 'meaningful_outcome', 'points': 1.5},
        'meaningful_boss_exchange': {'role': 'boss_exchange', 'points': .75},
    },
    'narrative_policy': 'Highest supported role per second, plus a bounded reward for each fully retained qualifying Boss highlight category.',
    'dialogue_method': 'quality_duration_weighted',
    'dialogue_formula': 'd_i=C_i*K_i*U_i/L_i; D=sum(L_i*d_i)/sum(L_i)=sum(C_i*K_i*U_i)/sum(L_i)',
    'dialogue_scale': {'0':'No contribution or pure repetition','3':'Ordinary relevant exchange',
                    '6':'Useful new explanation or reaction','8':'Distinctive joke, interpretation, or coordination',
                    '10':'Indispensable player expression for this edit'},
    'formula': 'd_i=C_i*K_i*U_i/L_i; D=sum(C_i*K_i*U_i)/sum(L_i); B=0.5*S+0.3*D+0.2*A; N=min(10,N_base+bonus); E=0.7*B+0.3*N',
    'dialogue_policy': 'Topic units, not ASR sentences. L includes repetition and useless waits retained for the dialogue; independent gameplay gaps are explicitly excluded. Useful setup, pauses, and responses may count in U. Unknown C/U stays pending with bounds, never silently invalid.',
}
BASE_WEIGHTS = {'scene': .5, 'dialogue': .3, 'sound': .2}


def union_ranges(ranges):
    result = []
    for a, b in sorted(ranges):
        if not all(type(t) in (int, float) and math.isfinite(t) for t in (a, b)) or a < 0 or b <= a:
            raise ValueError('Invalid scoring interval')
        if result and a <= result[-1][1]:
            result[-1][1] = max(result[-1][1], b)
        else:
            result.append([a, b])
    return result


def preview_projection(clips):
    """Portable exact microsecond projection, also used by the timeline UI."""
    return sorted([[c['track'], c['src'], math.floor(c['start'] * 1e6 + .5),
                    math.floor(c['end'] * 1e6 + .5)] for c in clips
                   if c['track'] in ('scenes', 'voice')])


def _distribution(ranges, rows, category, coefficients, fallback, overrides=()):
    duration = sum(b-a for a, b in ranges)
    buckets, references = {}, []
    covered = 0.
    for a, b in ranges:
        relevant = [r for r in rows if r['start'] < b and r['end'] > a]
        replacements = [r for r in overrides if r['start'] < b and r['end'] > a]
        cuts = sorted({a, b, *[max(a, min(b, r[k])) for r in relevant + replacements for k in ('start', 'end')]})
        for x, y in zip(cuts, cuts[1:]):
            mid = (x+y)/2
            hits = [r for r in relevant if r['start'] <= mid < r['end']]
            changes = [r for r in replacements if r['start'] <= mid < r['end']]
            if changes:
                row = changes[-1]; label = row['category']; ref = row['ref']; observed = True
            elif hits:
                row = hits[0]; label = row[category]; ref = row['ref']; observed = True
            else:
                label, ref, observed = 'uncovered', None, False
            key = label if label in coefficients or label == 'uncovered' else fallback
            buckets[key] = buckets.get(key, 0.) + y-x
            if observed: covered += y-x
            references.append({'start': x, 'end': y, 'category': key, 'source_category': label, 'ref': ref})
    terms = [{'category': k, 'seconds': v, 'share': v/duration,
              'coefficient': 0. if k == 'uncovered' else coefficients.get(k, coefficients.get(fallback, 0.)),
              'points': 10*v/duration*(0. if k == 'uncovered' else coefficients.get(k, coefficients.get(fallback, 0.)))}
             for k, v in sorted(buckets.items())]
    return {'score': sum(t['points'] for t in terms), 'coverage': covered/duration,
            'terms': terms, 'evidence': references}


def _sound_distribution(ranges, zones, speech, scenes):
    """Confidence gates presence; category values and evidenced combinations score value."""
    duration = sum(b-a for a,b in ranges)
    points = covered = legacy = 0.
    terms, evidence = [], []
    supporting = [r for r in speech if r.get('speaker') == 'npc'] + [r for r in scenes if r.get('category') == 'dialogue']
    for a,b in ranges:
        rows = [r for r in zones if r['start'] < b and r['end'] > a]
        cuts = sorted({a,b,*[max(a,min(b,r[k])) for r in rows + supporting for k in ('start','end')]})
        for x,y in zip(cuts,cuts[1:]):
            mid = (x+y)/2
            row = next((r for r in rows if r['start'] <= mid < r['end']), None)
            if row is None:
                continue
            covered += y-x
            confidence, thresholds = row.get('category_confidences'), row.get('category_thresholds')
            complete = (isinstance(confidence, dict) and isinstance(thresholds, dict)
                        and all(k in confidence and k in thresholds for k in ('combat','speech','music')))
            if row['type'] == 'silence':
                labels, complete = ['silence'], True
            elif complete:
                for k in ('combat','speech','music'):
                    if not all(type(v) in (int,float) and math.isfinite(v) and 0 <= v <= 1 for v in (confidence[k], thresholds[k])):
                        raise ValueError('Invalid sound category confidence/threshold')
                labels = [k for k in ('combat','speech','music') if confidence[k] >= thresholds[k]] or ['ambience']
            else:
                labels = [row['type']] if row['type'] in MODEL['sound_coefficients'] else []
                if row.get('has_speech') and 'speech' not in labels:
                    labels.append('speech')
                legacy += y-x
            base = 10*max((MODEL['sound_coefficients'][k] for k in labels), default=0.)
            combo = 'speech' in labels and 'music' in labels
            refs = [r['ref'] for r in supporting if r['start'] <= mid < r['end']]
            bonus = (1. + bool(refs)) if combo else 0.
            value = min(10., base+bonus)
            contribution = (y-x)/duration*value
            points += contribution
            terms.append(dict(category='+'.join(labels) or 'unknown', seconds=y-x, share=(y-x)/duration,
                              coefficient=value/10, points=contribution, base_score=base, bonus=bonus))
            evidence.append(dict(start=x,end=y,ref=row['ref'],source_category=row['type'],labels=labels,
                                 task_id=row.get('task_id'),
                                 category_confidences=confidence,category_thresholds=thresholds,
                                 supporting_refs=refs,status='assessed' if complete else 'legacy_provisional'))
    return dict(method=MODEL['sound_method'],score=points,coverage=covered/duration,
                legacy_seconds=legacy,terms=terms,evidence=evidence)


def score_intervals(ranges, scenes, zones, speech, *, narrative_annotations, dialogue_units,
                    scene_overrides=(), voice_sources=None):
    """Score with v3 only. Empty assessment lists are explicit pending input."""
    if not isinstance(narrative_annotations, list) or not isinstance(dialogue_units, list):
        raise ValueError('v3 requires narrative_annotations and dialogue_units lists; use [] for pending assessments')
    ranges = union_ranges(ranges)
    duration = sum(b-a for a, b in ranges)
    if duration <= 0:
        raise ValueError('Cannot score an empty selection')
    scene_rows = [dict(r, ref=f'result/scenes.json#/scenes/{i} (sc{r["idx"]})') for i, r in enumerate(scenes)]
    zone_rows = [dict(r, ref=f'result/game_sound.json#/zones/{i} (zn{i})') for i, r in enumerate(zones)]
    scene = _distribution(ranges, scene_rows, 'category', MODEL['scene_coefficients'], 'unknown', scene_overrides)
    sound = _sound_distribution(ranges, zone_rows,
        [dict(r, ref=f'result/speech.json#/speech/{i}') for i,r in enumerate(speech)], scene_rows)
    narrative = _narrative_distribution(ranges, narrative_annotations)
    dialogue = _dialogue_quality(ranges, speech, dialogue_units, voice_sources)
    components = dict(scene=scene, sound=sound, narrative=narrative, dialogue=dialogue)
    weighted = {key: components[key]['score']*weight for key, weight in MODEL['weights'].items()}
    total = sum(weighted.values())
    provisional = (scene['coverage'] < .999999 or sound['coverage'] < .999999
                   or narrative['coverage'] < .999999 or narrative['reviewed_share'] < .999999
                   or dialogue['pending_count'] > 0 or sound['legacy_seconds'] > 0)
    return dict(model_id=MODEL['id'], intervals=ranges, duration=duration, **components,
                base_total=sum(components[key]['score']*weight for key, weight in BASE_WEIGHTS.items()),
                weighted=weighted, total=total,
                total_upper=total+MODEL['weights']['dialogue']*(dialogue['upper_score']-dialogue['score']),
                status='provisional' if provisional else 'scored',
                aggregation='Recomputed on union; NOT a sum or mean of event scores',
                limitations=[
                    'Narrative roles require cited content evidence; labels alone cannot establish boss identity, importance, or completeness.',
                    'Dialogue scores use assessed topic contribution, completeness and useful retained time; C/U estimates and unassessed units remain explicit. Upper bound varies unknown dialogue only, not all media uncertainty.'])


def _intersections(left,right):
    return union_ranges([[max(a,x),min(b,y)] for a,b in left for x,y in right if max(a,x)<min(b,y)])


def _dialogue_quality(ranges,speech,units,voice_sources):
    inventory={f'sp{i}':r for i,r in enumerate(speech) if r.get('speaker','').startswith('player')
               and (voice_sources is None or f'sp{i}' in voice_sources)
               and any(r['start']<b and r['end']>a for a,b in ranges)}
    terms=[];claimed=set();costs=[];ids=set()
    for u in units:
        if u.get('id') in ids:raise ValueError('Duplicate dialogue unit id')
        ids.add(u.get('id'));sources=u['speech_sources']
        if not sources or not u.get('reason') or not u.get('ref'):raise ValueError('Dialogue unit needs sources and evidence')
        if not any(src in inventory for src in sources):continue
        if claimed.intersection(sources):raise ValueError('A source dialogue cannot earn credit in multiple units')
        claimed.update(sources)
        C=u.get('contribution');K=u.get('completeness')
        if C is not None and (type(C) not in (int,float) or not math.isfinite(C) or not 0<=C<=10):raise ValueError('Invalid dialogue contribution')
        if type(K) not in (int,float) or K not in (0,1):raise ValueError('Dialogue completeness must be 0 or 1')
        original_cost=union_ranges(u['kept_intervals']);cost=_intersections(original_cost,ranges)
        if not cost:continue
        # Same unit cannot gain efficiency by scoring just its last sentence.
        full=all(src in inventory and any(a<=inventory[src]['start']+1e-6 and inventory[src]['end']<=b+1e-6 for a,b in ranges) for src in u.get('required_sources',sources))
        K=K if full else 0
        L=sum(b-a for a,b in cost)
        useful=u.get('useful_intervals')
        if useful is not None:
            useful=union_ranges(useful)
            if abs(sum(b-a for a,b in useful)-sum(b-a for a,b in _intersections(useful,original_cost)))>1e-6:raise ValueError('Useful dialogue time exceeds retained cost')
            useful=_intersections(useful,cost)
            U=sum(b-a for a,b in useful)
        else:U=None
        pending=C is None or U is None
        low=(C or 0)*K*(U or 0)/L
        upper=(10 if C is None else C)*K*(L if U is None else U)/L
        terms.append(dict(id=u['id'],title=u.get('title',''),speech_sources=sources,contribution=C,completeness=K,
            kept_intervals=cost,useful_intervals=useful,retained_seconds=L,useful_seconds=U,
            efficiency=None if U is None else U/L,score=low,upper_score=upper,status='pending' if pending else ('scored' if K else 'incomplete'),
            reason=u['reason'],useful_reason=u.get('useful_reason',''),ref=u['ref'],timing_basis=u.get('timing_basis','transcript/context estimate')))
        costs+=cost
    # Missing topic assessments remain in the cost and uncertainty; never disappear from the denominator.
    for src,r in inventory.items():
        if src in claimed:continue
        cost=_intersections([[r['start'],r['end']]],ranges)
        terms.append(dict(id='unassessed:'+src,title=r['text'],speech_sources=[src],contribution=None,completeness=1,
            kept_intervals=cost,useful_intervals=None,retained_seconds=sum(b-a for a,b in cost),useful_seconds=None,
            efficiency=None,score=0.,upper_score=10.,status='pending',reason='No topic-unit assessment; pending, not confirmed invalid',ref='result/speech.json#'+src))
        costs+=cost
    duration=sum(t['retained_seconds'] for t in terms)
    if abs(sum(b-a for a,b in union_ranges(costs))-duration)>1e-6:raise ValueError('Dialogue topic costs overlap; group simultaneous speakers instead of double counting')
    lower=sum(t['retained_seconds']*t['score'] for t in terms)/duration if duration else 0.
    upper=sum(t['retained_seconds']*t['upper_score'] for t in terms)/duration if duration else 0.
    return dict(method='quality_duration_weighted',score=lower,upper_score=upper,unit_count=len(terms),
        valid_count=sum(t['contribution'] is not None and t['contribution']>0 and t['completeness']==1 for t in terms),
        retained_seconds=duration,useful_seconds=sum(t['useful_seconds'] or 0 for t in terms),
        pending_count=sum(t['status']=='pending' for t in terms),units=terms,
        aggregation='Duration weighted average of topic quality; no count bonus; bounds vary unknown dialogue assessments only')


def _narrative_distribution(ranges, annotations):
    duration = sum(b-a for a,b in ranges); evidence=[]; buckets={}; covered=0.;reviewed=0.
    annotations=copy.deepcopy(annotations)
    bonuses = {}
    for row in annotations:
        union_ranges([[row['start'],row['end']]])
        if row['role'] not in MODEL['narrative_values'] or not row.get('ref') or not row.get('reason'):
            raise ValueError('Narrative annotation requires a known role and evidence')
        value=row.get('value',MODEL['narrative_values'][row['role']])
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=MODEL['narrative_values'][row['role']]:
            raise ValueError('Narrative score cannot exceed the role value')
        if row.get('complete') is not True and 'value' not in row:raise ValueError('Incomplete narrative unit needs explicit reduced value')
        fully_retained = False
        if row.get('requires_full_unit',False):
            required=row.get('required_intervals',[[row['start'],row['end']]])
            union_ranges(required)
            if any(x<row['start'] or y>row['end'] for x,y in required):raise ValueError('Required narrative intervals must be inside the annotation')
            fully_retained = bool(required) and all(
                any(a<=x+1e-6 and y<=b+1e-6 for a,b in ranges) for x,y in required)
            if not fully_retained:
                row['value']=min(value,4.)
                row['reason']+='；本次统计范围未保全必要单元，降为上下文贡献，最高4分'
        kind = row.get('bonus')
        if kind is not None:
            rule = MODEL['narrative_bonuses'].get(kind) if isinstance(kind, str) else None
            if (rule is None or rule['role'] != row['role'] or row['complete'] is not True
                    or row.get('basis') == 'category_prior' or not row.get('requires_full_unit')
                    or not row.get('required_intervals')):
                raise ValueError('Boss narrative bonus requires a complete, evidenced unit with explicit required intervals')
            if fully_retained:
                witness = dict(ref=row['ref'], reason=row['reason'], required_intervals=required)
                awarded = bonuses.setdefault(kind, dict(points=rule['points'], evidence=[]))
                if witness not in awarded['evidence']:
                    awarded['evidence'].append(witness)
    for a,b in ranges:
        rows=[r for r in annotations if r['start']<b and r['end']>a]
        cuts=sorted({a,b,*[max(a,min(b,r[k])) for r in rows for k in ('start','end')]})
        for x,y in zip(cuts,cuts[1:]):
            hits=[r for r in rows if r['start']<(x+y)/2<r['end']]
            if hits:
                row=max(hits,key=lambda r:(r.get('value',MODEL['narrative_values'][r['role']]),r.get('basis')!='category_prior'))
                role=row['role'];value=row.get('value',MODEL['narrative_values'][role]);covered+=y-x
                if row.get('basis')!='category_prior':reviewed+=y-x
                ref=row['ref'];reason=row['reason']
            else:role='unassessed';value=0.;ref=None;reason='No narrative assessment; pending, not confirmed low value'
            key=(role,value);buckets[key]=buckets.get(key,0.)+y-x
            evidence.append(dict(start=x,end=y,role=role,value=value,ref=ref,reason=reason))
    terms=[dict(role=role,value=value,seconds=seconds,share=seconds/duration,points=seconds/duration*value) for (role,value),seconds in sorted(buckets.items())]
    base_score = sum(t['points'] for t in terms)
    bonus_score = min(max(0., 10. - base_score), sum(item['points'] for item in bonuses.values()))
    return dict(score=base_score+bonus_score, base_score=base_score, bonus_score=bonus_score, bonuses=bonuses,
                coverage=covered/duration,reviewed_share=reviewed/duration,terms=terms,evidence=evidence)


def validate_scoring(score):
    if not isinstance(score, dict) or score.get('model_id') != MODEL['id']:
        raise ValueError('Only game-content-v3 scoring is supported')
    for key in ('scene', 'dialogue', 'sound', 'narrative'):
        value = score.get(key, {}).get('score')
        current = score.get('sound', {}).get('method') == MODEL['sound_method']
        ceiling = 10.000001 if current or key in ('dialogue', 'narrative') else 12.000001
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= ceiling:
            raise ValueError('Invalid score component')
    base = score.get('base_total')
    if type(base) not in (int, float) or not math.isfinite(base) or abs(base-sum(score[key]['score']*weight for key, weight in BASE_WEIGHTS.items())) > 1e-6:
        raise ValueError('Inconsistent base score')
    total = score.get('total')
    ceiling = 10.000001 if current else 10.980001
    if type(total) not in (int, float) or not math.isfinite(total) or not 0 <= total <= ceiling:
        raise ValueError('Invalid total score')
    if abs(sum(score[key]['score']*weight for key, weight in MODEL['weights'].items())-total) > 1e-6:
        raise ValueError('Inconsistent total score')
    if score['dialogue'].get('method') != MODEL['dialogue_method']:
        raise ValueError('v3 requires quality-duration-weighted dialogue')
    upper = score['dialogue'].get('upper_score')
    total_upper = score.get('total_upper')
    if type(upper) not in (int, float) or not math.isfinite(upper) or not score['dialogue']['score']-1e-6 <= upper <= 10.000001:
        raise ValueError('Invalid dialogue uncertainty bound')
    if type(total_upper) not in (int, float) or not math.isfinite(total_upper) or abs(total_upper-(total+MODEL['weights']['dialogue']*(upper-score['dialogue']['score']))) > 1e-6:
        raise ValueError('Invalid total uncertainty bound')
    if 'clip_projection' in score:
        projection = score['clip_projection']
        if not isinstance(projection, list):raise ValueError('Invalid score projection')
        for row in projection:
            if (not isinstance(row, list) or len(row) != 4 or row[0] not in ('scenes', 'voice') or not isinstance(row[1], str)
                    or any(type(t) is not int or t < 0 for t in row[2:]) or row[3] <= row[2]):raise ValueError('Invalid score projection')
    return score
