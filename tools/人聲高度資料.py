"""人聲高度（AI 人聲的「人聲細節」）用的濾波器 → 殘響/頭部/人聲高度.npz

python tools/人聲高度資料.py <資料夾>

資料夾＝放完整頭部量測的「殘響」資料夾：tools/殘響模擬.py --hrtf/--heads 做的 頭部/<代號>.npz（KU100 也可以是
hrtf_ku100.npz；完整頭部量測太大，沒有放進專案）。每個頭、每個高度（仰角 −15°、15°、30°）：
正前方仰角 deg 的頭部量測 ÷ 正前方平視（兩耳大小平均、1/3 八度平滑；最近三個量測點內插、大小取對數平均）
→ 200 Hz 以下、17 kHz 以上不動 → 最小相位濾波器（96 kHz、2048 點，最後 256 點淡出）。
只加「聽起來在多高」的音色線索（耳廓的峰谷），大小、時間不變；平視＝不加（不存）"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "殘響", "頭部", "人聲高度.npz")
DEGS = (-15, 15, 30)


def minphase(mag):
    """大小 → 最小相位的頻率響應（倒頻譜法）"""
    n = 2 * (len(mag) - 1)
    c = np.fft.irfft(np.log(np.maximum(mag, 1e-8)), n)
    c[1:n // 2] *= 2
    c[n // 2 + 1:] = 0
    return np.exp(np.fft.rfft(c, n))


def smooth_third(mag):
    """1/3 八度平滑（能量平均）"""
    cs = np.concatenate([[0], np.cumsum(mag ** 2)])
    i = np.arange(len(mag))
    lo = np.floor(i / 2 ** (1 / 6)).astype(int)
    hi = np.minimum(np.ceil(i * 2 ** (1 / 6)).astype(int) + 1, len(mag))
    return np.sqrt((cs[hi] - cs[lo]) / np.maximum(hi - lo, 1))


def front(d, el, nf=8192):
    """正前方、仰角 el 的兩耳平均大小（最近三個量測點、大小取對數平均）"""
    U, h = d["dirs"].astype(float), d["hrir"]
    e = np.radians(el)
    v = np.array([np.cos(e), 0.0, np.sin(e)])
    ang = np.degrees(np.arccos(np.clip(U @ v, -1, 1)))
    idx = np.argsort(ang)[:3]
    w = 1 / (ang[idx] + 0.5) ** 2
    w /= w.sum()
    mag = np.abs(np.fft.rfft(h[idx].astype(float), nf, axis=2))   # (3, 2, nf/2+1)
    return np.exp((w[:, None, None] * np.log(np.maximum(mag, 1e-8))).sum(0)).mean(0)


def filt(d, deg):
    f = np.fft.rfftfreq(8192, 1 / 96000)
    r = np.clip(smooth_third(front(d, deg)) / np.maximum(smooth_third(front(d, 0.0)), 1e-9), 0.25, 4)
    w = np.clip((f - 150) / 100, 0, 1) * np.clip((17000 - f) / 2000, 0, 1)   # 200 Hz 以下、17 kHz 以上不動
    h = np.fft.irfft(minphase(np.exp(w * np.log(r))), 8192)[:2048]
    h[-256:] *= np.linspace(1, 0, 256)
    return h


def main():
    src = sys.argv[1]
    heads = ["KU100"] + sorted((h for h in os.listdir(os.path.dirname(OUT)) if os.path.isdir(os.path.join(os.path.dirname(OUT), h))),
                               key=lambda h: int(h[1:]))
    out = {"deg": np.array(DEGS, np.int16)}
    for hid in heads:
        p = os.path.join(src, "頭部", f"{hid}.npz")
        if hid == "KU100" and not os.path.exists(p):
            p = os.path.join(src, "hrtf_ku100.npz")
        d = np.load(p)
        out[hid] = np.stack([filt(d, deg) for deg in DEGS]).astype(np.float32)
        print(hid, " ".join(f"{deg:+d}°：{20 * np.log10(np.abs(np.fft.rfft(x, 8192)).max()):+.1f} dB" for deg, x in zip(DEGS, out[hid])))
    np.savez_compressed(OUT, **out)
    print(OUT, os.path.getsize(OUT) // 1024, "KB")


if __name__ == "__main__":
    main()
