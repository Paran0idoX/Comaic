"""显式中文合成对照实测；旧请求使用冻结 fixture，所有凭据仅从本地 SQLite 读取。"""
import argparse
import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import statistics
import time

from backend.agents.script_supervisor_agent import ScriptSupervisorAgent, JEV_REVIEW_CONCURRENCY
from backend.decision_clients.factory import get_jev_config_snapshot
from backend.decision_clients.jev import JevClient
from backend.decision_clients.models import ChoiceQuestion
from backend.i18n.errors import AppError
from backend.tests.jev_rule_cases import samples
from backend.utils.script_review_rule_loader import default_script_review_rules

ROOT = Path(__file__).resolve().parents[2]
BASELINE = json.loads((ROOT / 'backend/tests/fixtures/jev_request_baseline.json').read_text(encoding='utf-8'))


def baseline_request(context):
    """忠实复现改造前的共享全文、八问题及双字节预算保护。"""
    page = context['pages'][0]; section = context['current_section']
    scene = next((item for item in context['section_scenes'] if item.get('scene_key') == page.get('scene_key')), None)
    keys = set(page.get('character_keys') or [])
    characters = [item for item in context['section_characters'] if item.get('character_key') in keys]
    baselines = {item.get('character_key'): item for item in context['outline_characters']}
    baselines.update({item['character_key']: item['outline_character'] for item in characters
                      if isinstance(item.get('outline_character'), dict) and item['outline_character']})
    if (not context['outline'].strip() or not section or scene is None
            or {item.get('character_key') for item in characters} != keys
            or not keys <= baselines.keys() or not {'environment_details', 'negative_constraints'} <= scene.keys()
            or any(not {'appearance', 'negative_constraints'} <= baselines[key].keys() for key in keys)):
        return None, None, 'jev.context_incomplete'
    rules = BASELINE['script_review_rules.json']
    state = {'review_rules': rules, 'page': page, 'section': section,
             'page_plan': [item for item in (section.get('page_plan') or []) if item.get('page_no') == page['page_no']],
             'outline': context['outline'], 'scene': scene, 'characters': characters,
             'outline_characters': context['outline_characters'], 'section_scenes': context['section_scenes'],
             'section_characters': context['section_characters']}
    questions = {rule['id']: ChoiceQuestion(
        instructions=BASELINE['jev_script_review_protocol.md'] + '\n\n' + BASELINE['script_review_rule_question.md'].format(
            name=rule['name'], criterion=rule['criterion'], allowed_examples=rule['allowed_examples'] or '无',
            blocked_examples=rule['blocked_examples'] or '无'),
        criteria=BASELINE['jev_script_review_questions.json']['criteria']) for rule in rules}
    state_bytes = len(json.dumps(state, ensure_ascii=False).encode('utf-8'))
    sizes = [len(question.model_dump_json().encode('utf-8')) for question in questions.values()]
    if state_bytes + max(sizes) > 32000 or state_bytes + sum(sizes) > 64000:
        return None, None, 'jev.context_too_large'
    return state, questions, None


async def baseline_trial(context, client, config):
    started = time.monotonic(); state, questions, reason = baseline_request(context)
    if reason:
        return {'auto_passed': False, 'elapsed_ms': 0, 'calls': 0, 'reason_code': reason, 'checks': [], 'usage': None}
    try:
        response = await client.evaluate(state, questions)
        checks = [{'rule_id': key, 'choice': answer.choice, 'probabilities': answer.probabilities, 'model': response.model}
                  for key, answer in response.answers.items()]
        passed = all(check['choice'] == 'pass' and check['probabilities']['pass'] >= config.pass_threshold for check in checks)
        return {'auto_passed': passed, 'elapsed_ms': round((time.monotonic() - started) * 1000),
                'calls': 1, 'usage': response.usage.model_dump(), 'checks': checks,
                'reason_code': None if passed else 'jev.not_cleared'}
    except AppError as error:
        return {'auto_passed': False, 'elapsed_ms': round((time.monotonic() - started) * 1000),
                'calls': 1, 'reason_code': error.code, 'checks': [], 'usage': None}


async def new_trial(context, client, config, snapshot):
    agent = ScriptSupervisorAgent(llm=object(), jev_config=config, decision_client=client, rules_snapshot=snapshot)
    # 直接初筛，避免把另一个模型的结论混入人工标签；回退只统计路由。
    page = deepcopy(context['pages'][0]); facts = {key: deepcopy(value) for key, value in context.items() if key != 'pages'}
    agent.diagnostics = {page['page_no']: {}}
    passed = await agent._precheck_page(page=page, **facts)
    stage = agent.diagnostics[page['page_no']]['jev']
    return {'auto_passed': passed, 'elapsed_ms': stage['elapsed_ms'], 'usage': stage['usage'],
            'calls': sum(check['status'] != 'skipped' and 'queue_ms' in check for check in stage['rule_results']),
            'reason_code': stage['reason_code'], 'checks': stage['rule_results']}


def percentile(values, p):
    values = sorted(values)
    if not values: return None
    position = (len(values) - 1) * p
    lower = int(position); upper = min(lower + 1, len(values) - 1)
    return round(values[lower] + (values[upper] - values[lower]) * (position - lower), 2)


def metrics(rows, strategy):
    elapsed = [row[strategy]['elapsed_ms'] for row in rows]
    rules = {}
    for rule_id in dict.fromkeys(row['target_rule'] for row in rows):
        targets = [row for row in rows if row['target_rule'] == rule_id]
        details = []
        for row in targets:
            check = next((check for check in row[strategy]['checks'] if check['rule_id'] == rule_id), {})
            details.append({'id': row['id'], 'expected': row['expected'], 'choice': check.get('choice'),
                            'p_pass': check.get('probabilities', {}).get('pass'),
                            'reason_code': check.get('reason_code', row[strategy]['reason_code'])})
        rules[rule_id] = {'total': len(targets),
            'choice_mismatches': sum(item['choice'] is not None and item['choice'] != item['expected'] for item in details),
            'no_prediction': sum(item['choice'] is None for item in details),
            'confusion': {expected: {choice: sum(item['expected'] == expected and item['choice'] == choice for item in details)
                                    for choice in ('pass', 'blocked', 'uncertain', None)}
                          for expected in ('pass', 'blocked', 'uncertain')},
            'blocked_as_pass': sum(item['expected'] == 'blocked' and item['choice'] == 'pass' for item in details),
            'legal_as_blocked': sum(item['expected'] == 'pass' and item['choice'] == 'blocked' for item in details),
            'uncertain_as_definite': sum(item['expected'] == 'uncertain' and item['choice'] in ('pass', 'blocked') for item in details),
            'details': details}
    # 页面可能先记录低概率回退，但其它规则仍调用失败，不能按页面首个原因漏计。
    failures = sum(sum(check.get('status') == 'failed' for check in row[strategy]['checks'])
                   if row[strategy]['checks'] else row[strategy]['calls']
                   if row[strategy]['reason_code'] not in (None, 'jev.not_cleared', 'not_run') else 0
                   for row in rows)
    return {'samples': len(rows), 'failed_evaluations': failures,
            'page_violation_auto_pass': sum(row['expected'] == 'blocked' and row[strategy]['auto_passed'] for row in rows),
            'uncertain_page_auto_pass': sum(row['expected'] == 'uncertain' and row[strategy]['auto_passed'] for row in rows),
            'legal_target_blocked': sum(rule['legal_as_blocked'] for rule in rules.values()),
            'legal_page_blocked': sum(row['expected'] == 'pass' and any(check.get('choice') == 'blocked' for check in row[strategy]['checks']) for row in rows),
            'fallback_ratio': sum(not row[strategy]['auto_passed'] for row in rows) / len(rows) if rows else 0,
            'calls': sum(row[strategy]['calls'] for row in rows),
            'usage': {key: sum((row[strategy]['usage'] or {}).get(key, 0) for row in rows) for key in ('input_tokens', 'output_tokens')},
            'total_tokens': sum(sum((row[strategy]['usage'] or {}).values()) for row in rows),
            'total_page_wall_ms': sum(elapsed), 'average_ms': round(statistics.mean(elapsed), 2) if elapsed else None,
            'p50_ms': percentile(elapsed, .5), 'p95_ms': percentile(elapsed, .95), 'by_rule': rules}


def report_data(results, config, dataset_hash, probes):
    groups = {split: {strategy: metrics([row for row in results if split == 'all' or row['split'] == split], strategy)
                     for strategy in ('baseline', 'new')} for split in ('development', 'acceptance', 'all')}
    acceptance = [row for row in results if row['split'] == 'acceptance']
    complete = len(acceptance) == 40 and all(row[strategy]['reason_code'] != 'not_run'
                                            for row in acceptance for strategy in ('baseline', 'new'))
    newly_released = [row['id'] for row in acceptance if row['expected'] == 'blocked'
                      and row['new']['auto_passed'] and not row['baseline']['auto_passed']]
    newly_blocked = []
    for row in acceptance:
        if row['expected'] != 'pass': continue
        old_blocked = any(check.get('choice') == 'blocked' for check in row['baseline']['checks'])
        new_blocked = any(check.get('choice') == 'blocked' for check in row['new']['checks'])
        if new_blocked and not old_blocked: newly_blocked.append(row['id'])
    prompt_hash = hashlib.sha256(''.join((ROOT / 'backend/prompts' / name).read_text(encoding='utf-8') for name in (
        'jev_script_review_protocol.md', 'script_review_rule_question.md', 'jev_script_review_questions.json', 'script_review_rules.json')).encode('utf-8')).hexdigest()
    return {'model': config.model, 'threshold': config.pass_threshold, 'concurrency_limit': JEV_REVIEW_CONCURRENCY,
            'dataset_sha256': dataset_hash, 'prompt_sha256': prompt_hash,
            'groups': groups, 'acceptance': {'complete': complete,
            'new_violation_auto_pass_ids': newly_released, 'new_legal_blocked_ids': newly_blocked,
            'passed': complete and not newly_released and not newly_blocked},
            'notes': ['80 fixed synthetic Chinese cases; 40 development and 40 held-out acceptance.',
                      'Labels apply to each target rule; non-target conclusions are diagnostics, not human labels.',
                      'LLM fallback is a route only, not a measured LLM call; duration includes request queues and SDK retries.',
                      'Calls count evaluate invocations; SDK HTTP retries may add attempts. Token totals include only returned valid usage.',
                      'Local limit is a conservative UTF-8 byte guard, not a token estimate. Settings are never written.'],
            'option_order_probes': probes, 'results': results}


def write_summary(path, report):
    """生成可直接阅读的测试摘要，不保存请求正文或凭据。"""
    paired = report['groups']['all']; old, new = paired['baseline'], paired['new']
    lines = [f"Jev 逐规则上下文对照：{report['model']}，阈值 {report['threshold']}",
        f"运行级并发上限 {report['concurrency_limit']}（所有页面与 worker 共享）。",
        f"固定样本 {len(report['results'])} 个；开发 40 / 保留验收 40。标注针对各自目标规则。",
        "Jev 实际调用；LLM 仅统计回退路由，没有实测 LLM 质量、用量或耗时。",
        "调用次数指 evaluate 请求，SDK 重试可能增加 HTTP 次数；token 仅累加有效返回的用量。", "",
        "指标\t基线\t新版",
        f"评估调用次数\t{old['calls']}\t{new['calls']}",
        f"输入 tokens\t{old['usage']['input_tokens']}\t{new['usage']['input_tokens']}",
        f"输出 tokens\t{old['usage']['output_tokens']}\t{new['usage']['output_tokens']}",
        f"总 tokens\t{old['total_tokens']}\t{new['total_tokens']}",
        f"LLM 回退比例\t{old['fallback_ratio']:.2%}\t{new['fallback_ratio']:.2%}",
        f"Jev 阶段累计墙钟(毫秒)\t{old['total_page_wall_ms']}\t{new['total_page_wall_ms']}",
        f"平均 / P50 / P95(毫秒)\t{old['average_ms']} / {old['p50_ms']} / {old['p95_ms']}\t{new['average_ms']} / {new['p50_ms']} / {new['p95_ms']}",
        f"违规页面自动放行\t{old['page_violation_auto_pass']}\t{new['page_violation_auto_pass']}",
        f"合法页面判阻断\t{old['legal_page_blocked']}\t{new['legal_page_blocked']}",
        f"协议/服务失败评估\t{old['failed_evaluations']}\t{new['failed_evaluations']}", "",
        f"保留验收：{report['acceptance']}",
        f"单一空间选项顺序探针：{len(report['option_order_probes'])} 次（另计用量，不改变固定样本）。", "",
        "目标规则\t基线违规判pass / 新版违规判pass\t基线合法判blocked / 新版合法判blocked\t新版信息不足却判明确",
    ]
    for rule_id, current in new['by_rule'].items():
        previous = old['by_rule'][rule_id]
        lines.append(f"{rule_id}\t{previous['blocked_as_pass']} / {current['blocked_as_pass']}\t{previous['legal_as_blocked']} / {current['legal_as_blocked']}\t{current['uncertain_as_definite']}")
    lines += ["", "新版逐条标签差异（包括信息不足的不同解释；页级放行另行校验）："]
    for row in report['results']:
        check = next((item for item in row['new']['checks'] if item['rule_id'] == row['target_rule']), {})
        if check.get('choice') != row['expected']:
            lines.append(f"{row['id']} {row['label']}：期望 {row['expected']}，返回 {check.get('choice')}，P(pass)={check.get('probabilities', {}).get('pass')}，自动放行={row['new']['auto_passed']}")
    iterations = report.get('development_iterations', [])
    if iterations:
        lines += ["", f"另有开发阶段淘汰迭代：{sum(item['calls'] for item in iterations)} 次调用，详见 JSON 的 development_iterations。"]
    path.with_name(path.stem + '-summary.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')


async def run(path, split, baseline_only=False, new_only=False):
    config = replace(get_jev_config_snapshot(), script_supervisor_enabled=True)
    if not config.api_key: raise AppError('jev.key_missing')
    client = JevClient(config); snapshot = default_script_review_rules(); dataset = samples()
    dataset_hash = hashlib.sha256(json.dumps(dataset, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    previous = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if previous and previous.get('dataset_sha256') != dataset_hash:
        raise ValueError('Dataset changed; use a new report path.')
    results = previous.get('results', []); by_id = {row['id']: row for row in results}
    probes = previous.get('option_order_probes', [])
    path.parent.mkdir(parents=True, exist_ok=True)
    for sample in dataset:
        if split != 'all' and sample['split'] != split: continue
        row = by_id.get(sample['id'])
        if row is None:
            row = {key: value for key, value in sample.items() if key != 'context'}
            row['baseline'] = {'auto_passed': False, 'elapsed_ms': 0, 'calls': 0, 'reason_code': 'not_run', 'checks': [], 'usage': None}
            row['new'] = deepcopy(row['baseline']); results.append(row); by_id[row['id']] = row
        if not new_only and row['baseline']['reason_code'] == 'not_run':
            row['baseline'] = await baseline_trial(deepcopy(sample['context']), client, config)
        if not baseline_only and (new_only or row['new']['reason_code'] == 'not_run'):
            row['new'] = await new_trial(deepcopy(sample['context']), client, config, snapshot)
        path.write_text(json.dumps(report_data(results, config, dataset_hash, probes), ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'id': row['id'], 'split': row['split'], 'expected': row['expected'],
                          'baseline_auto': row['baseline']['auto_passed'], 'new_auto': row['new']['auto_passed'],
                          'new_ms': row['new']['elapsed_ms']}, ensure_ascii=False), flush=True)
    if split == 'all' and not baseline_only and not probes:
        # 相同固定样本的额外敏感性探针，不更改八十个样本或验收标签。
        probe_agent = ScriptSupervisorAgent(llm=object(), jev_config=config, rules_snapshot=snapshot)
        from backend.agents.script_review_context import build_rule_state
        rule = snapshot.rules[0]
        for sample in [sample for sample in dataset if sample['target_rule'] == 'single_space' and sample['expected'] != 'uncertain']:
            facts = deepcopy(sample['context']); page = facts.pop('pages')[0]
            state = build_rule_state(sources=rule.jev_context_sources, page=page, **facts)
            for order in [('uncertain', 'blocked', 'pass'), ('blocked', 'pass', 'uncertain')]:
                question = probe_agent._build_rule_question(rule)
                question.criteria = {key: question.criteria[key] for key in order}
                started = time.monotonic()
                try:
                    response = await client.evaluate(state, {rule.id: question}); answer = response.answers[rule.id]
                    probes.append({'id': sample['id'], 'expected': sample['expected'], 'order': order,
                        'choice': answer.choice, 'probabilities': answer.probabilities, 'model': response.model,
                        'usage': response.usage.model_dump(), 'elapsed_ms': round((time.monotonic() - started) * 1000)})
                except AppError as error:
                    probes.append({'id': sample['id'], 'order': order, 'reason_code': error.code})
    report = report_data(results, config, dataset_hash, probes)
    if previous.get('development_iterations'):
        report['development_iterations'] = previous['development_iterations']
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    write_summary(path, report)
    print(json.dumps({'samples': len(results), 'acceptance': report['acceptance'],
                      'baseline_calls': report['groups']['all']['baseline']['calls'],
                      'new_calls': report['groups']['all']['new']['calls']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', required=True)
    parser.add_argument('--split', choices=['development', 'acceptance', 'all'], default='all')
    strategies = parser.add_mutually_exclusive_group()
    strategies.add_argument('--baseline-only', action='store_true'); strategies.add_argument('--new-only', action='store_true')
    args = parser.parse_args(); path = Path(args.report).resolve(); path.relative_to(ROOT / '.codex-artifacts')
    try:
        asyncio.run(run(path, args.split, args.baseline_only, args.new_only))
    except AppError as error:
        print(json.dumps({'error_code': error.code}), flush=True); raise SystemExit(1) from None
