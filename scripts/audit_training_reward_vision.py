"""用只读实机截图复核历练奖励视觉：原版 observe_reward_marker 决策 + 原始模板最高分。

不启动游戏、不取帧、不发输入。用法（在仓库根目录）：
  <ok-sp python> scripts/audit_training_reward_vision.py [evidence_root] [--json]
evidence_root 下默认读取 v035-reward-live-0136 与 v035-reward-live-0155 的原始 PNG；
带 annotat 字样的旧标注图会跳过。截图为外部授权证据，不随脚本或包分发。
"""
import argparse
import json
import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings('ignore')
ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np
from ok.feature.FeatureSet import FeatureSet

from src.daily_flow.modules import training_reward_vision as rv
from src.daily_flow.template_match import Feature, unique_hit

DIRS = ('v035-reward-live-0136', 'v035-reward-live-0155')
RAW = (
    ('mark_center', 'training_mark', (360, 140, 1560, 435)),
    ('close_center', 'training_mark_close', (360, 140, 1560, 435)),
    ('side_center', 'training_reward_side', (1510, 305, 1700, 495)),
    ('mark_left', 'training_mark', (155, 300, 372, 585)),
    ('close_left', 'training_mark_close', (155, 300, 372, 585)),
    ('side_left', 'training_reward_side', (155, 300, 372, 585)),
    ('mark_right', 'training_mark', (1548, 300, 1765, 585)),
    ('side_right', 'training_reward_side', (1548, 300, 1765, 585)),
)


def best(frame, features, name, box, gray=False):
    template = features.feature_dict['sp_auto_'+name].mat
    x, y, r, b = box
    crop = frame[y:b, x:r]
    if gray:
        crop = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    score = cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED)
    _, top, _, at = cv2.minMaxLoc(score)
    h, w = template.shape[:2]
    return {'score': round(float(top), 4), 'point': [x+at[0]+w//2, y+at[1]+h//2]}


def evaluate(path, features):
    frame = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if frame is None or frame.shape[:2] != (1080, 1920):
        raise ValueError(f'{path}: 需要 1920x1080 原始帧')
    def hit(name, x, y, r, b, threshold=.90):
        return unique_hit(frame, features, Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080)), threshold)
    def edge_hit(name, x, y, r, b, threshold):
        return unique_hit(frame, features, Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080)),
                          threshold, gray=True)
    cache = {}
    def glow():
        if 'value' not in cache:
            names = ['sp_auto_'+k for k in rv.GLOW_SHAPES]
            cache['value'] = (rv.glow_marker(frame, [features.feature_dict[k].mat for k in names])
                              if all(features.feature_exists(k) for k in names) else None)
        return cache['value']
    def bright_key():
        return (features.feature_exists('sp_auto_hud_h')
                and rv.key_inside(frame, features.feature_dict['sp_auto_hud_h'].mat))
    evidence = {}
    view = rv.observe_reward_marker(frame, hit, edge_hit, evidence, glow=glow, bright_key=bright_key)
    raw = {key: best(frame, features, name, box) for key, name, box in RAW}
    raw['hud_h'] = best(frame, features, 'hud_h', (310, 25, 365, 88))
    raw['hud_alt'] = best(frame, features, 'hud_alt', (1780, 77, 1895, 135))
    return {
        'frame': f'{path.parent.name}/{path.name}',
        'page': view.page,
        'reward_marker': list(view.reward_marker) if view.reward_marker else None,
        'reward_edge': list(view.reward_edge) if getattr(view, 'reward_edge', None) else None,
        'evidence': {k: list(v) for k, v in evidence.items()},
        'glow_marker': list(glow()) if glow() else None,
        'raw': raw,
    }


def main():
    default_root = ROOT.parents[3] / 'reports' / 'evidence'
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('evidence_root', nargs='?', default=str(default_root), type=Path)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    assets = ROOT / 'assets'
    features = FeatureSet(False, str(assets/'features.json'), 0, 0, template_folder=str(assets/'templates'))
    features.check_size(np.zeros((1080, 1920, 3), np.uint8))
    rows = []
    for directory in DIRS:
        for path in sorted((args.evidence_root / directory).glob('*.png')):
            if 'annotat' in path.name.lower():
                continue
            rows.append(evaluate(path, features))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for row in rows:
        raw = row['raw']
        def fmt(key):
            item = raw[key]
            return f"{item['score']:.3f}@{tuple(item['point'])}"
        print(f"- `{row['frame']}`: page=`{row['page']}`, marker=`{row['reward_marker']}`, "
              f"edge=`{row['reward_edge']}`, glow=`{row['glow_marker']}`, evidence=`{row['evidence']}`")
        print(f"  - raw: mark_center {fmt('mark_center')}; close_center {fmt('close_center')}; "
              f"side_center {fmt('side_center')}; mark_left {fmt('mark_left')}; "
              f"close_left {fmt('close_left')}; side_left {fmt('side_left')}; "
              f"mark_right {fmt('mark_right')}; side_right {fmt('side_right')}")
        print(f"  - HUD: hud_h {fmt('hud_h')}; hud_alt {fmt('hud_alt')}")


if __name__ == '__main__':
    main()
