# 北教堂区电网的脚手架方块

接续 #800、#836 和 #857。在 exploration/grid_core.py 中复用原生 FrameGate 和电网距离读数，增加两帧唯一金色方块候选及位置偏差。tests/test_grid_core.py 验证同一目标、旧帧、离场、冲突和位置变化。只提供观察结果，不接手窗口和按键。
