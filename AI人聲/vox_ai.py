"""AI 人聲／樂器分離（本機、用顯示卡）。調音台開了 AI 時，分離度外掛（在 Equalizer APO 裡）把聲音透過共用記憶體交給
這支程式，這支程式每 1 秒算一次最近幾秒、寫回去；外掛整條多延遲一點等它（沒在跑、來不及時外掛自己用 DSP 分）。
模型（2026-11-09 換成兩個一起算）：
- BS-RoFormer SW（bs_roformer_sw\\，6 軌：貝斯、鼓、其他、人聲、吉他、鋼琴；MVSEP Multisong 的 SDR：
  貝斯 14.6、鼓 14.1、人聲 11.3、吉他 9.1、鋼琴 7.8 dB）
- BS-RoFormer viperx ep_317（只有人聲，Multisong 10.9 dB，UVR 的公開模型庫）
- unwa BS-RoFormer Resurrection（只有人聲，殘渣少；「少殘渣」模式）
人聲＝兩個模型一起看（refine：低頻平均、高頻取兩者較小）；鼓、貝斯、吉他、鋼琴用 SW（聽喇叭的「舞台」要用時才寫）。
模型由調音台下載（人聲細節 → 安裝），檔名、來源見 耳機調音台.pyw 的 AI_FILES；這裡的程式碼不含模型"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
CKPT = os.path.join(HERE, "model_bs_roformer_ep_317_sdr_12.9755.ckpt")
SW_CKPT = os.path.join(HERE, "bs_roformer_sw", "BS-Rofo-SW-Fixed.ckpt")
SW_YAML = os.path.join(HERE, "bs_roformer_sw", "BS-Rofo-SW-Fixed.yaml")
SW_STEMS = ("bass", "drums", "other", "vocals", "guitar", "piano")  # SW 輸出的順序
SR = 44100
CONFIG = dict(dim=512, depth=12, stereo=True, num_stems=1, time_transformer_depth=1, freq_transformer_depth=1,
              linear_transformer_depth=0,
              freqs_per_bands=(2,) * 24 + (4,) * 12 + (12,) * 8 + (24,) * 8 + (48,) * 8 + (128, 129),
              dim_head=64, heads=8, attn_dropout=0.1, ff_dropout=0.1, flash_attn=True, dim_freqs_in=1025,
              stft_n_fft=2048, stft_hop_length=441, stft_win_length=2048, stft_normalized=False, mask_estimator_depth=2,
              multi_stft_resolution_loss_weight=1.0, multi_stft_resolutions_window_sizes=(4096, 2048, 1024, 512, 256),
              multi_stft_hop_size=147, multi_stft_normalized=False)


def load_model(device):
    """viperx（只有人聲）"""
    import torch
    from bs_roformer.bs_roformer import BSRoformer
    m = BSRoformer(**CONFIG)
    m.load_state_dict(torch.load(CKPT, map_location="cpu"))
    return m.eval().to(device)


def load_yaml_model(ckpt, yml, device):
    """BS-RoFormer：設定照它自己的 yaml（只拿 BSRoformer 認得的參數）"""
    import inspect
    import torch
    import yaml
    from bs_roformer.bs_roformer import BSRoformer

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_constructor("tag:yaml.org,2002:python/tuple", lambda ld, node: tuple(ld.construct_sequence(node)))
    with open(yml, encoding="utf-8") as f:
        cfg = yaml.load(f, Loader=Loader)["model"]
    ok = set(inspect.signature(BSRoformer.__init__).parameters)
    m = BSRoformer(**{k: v for k, v in cfg.items() if k in ok})
    sd = torch.load(ckpt, map_location="cpu")
    m.load_state_dict(sd.get("state_dict", sd) if isinstance(sd, dict) and "state_dict" in sd else sd)
    return m.eval().to(device)


def load_sw(device):
    """BS-RoFormer SW（6 軌）"""
    return load_yaml_model(SW_CKPT, SW_YAML, device)


# 少殘渣模式（2026-11-30：很密的歌人聲分出來粗糙 → 依風格換模型）：unwa 的 BS-RoFormer「Resurrection」（只有人聲，
# dim 256，比 viperx 小很多、算得快）。調音台寫 vox_profile.json {"vocal": "std"|"clean"}：clean＝人聲只用這個模型
# （不跟 SW 平均：SW 的人聲混到的樂器比較多），樂器（舞台）照樣用 SW。這支程式把現在用的模型寫到 vox_status.json
RES_CKPT = os.path.join(HERE, "bs_roformer_resurrection", "BS-Roformer-Resurrection.ckpt")
RES_YAML = os.path.join(HERE, "bs_roformer_resurrection", "BS-Roformer-Resurrection-Config.yaml")
PROFILE = os.path.join(HERE, "vox_profile.json")
STATUS = os.path.join(HERE, "vox_status.json")
# 補厚度（2026-11-30：少殘渣粗糙感少了，但人聲有點薄）：少殘渣的模型把拿不準的聲音都給樂器，人聲的胸腔、
# 厚度（低頻）也少了；粗糙的顆粒在高頻 → 500 Hz 以下用兩個模型的平均（viperx 比較飽滿）、900 Hz 以上只用 Resurrection，
# 中間平順過渡。VOX_BODY=0 關掉（只用 Resurrection，最快）
BODY = os.environ.get("VOX_BODY", "1") != "0"
MODEL_NAMES = {"std": "標準（viperx＋SW：低頻平均、高頻取兩者較小）",
               "clean": "少殘渣（unwa Resurrection＋viperx：低頻平均補厚度、高頻取兩者較小）" if BODY else "少殘渣（unwa Resurrection）"}


def body_blend(yr, yv, lo=500.0, hi=900.0):
    """yr＝Resurrection、yv＝viperx 的人聲 [1, 2, T]（44.1 kHz）→ 低頻平均、高頻 Resurrection"""
    import torch
    T = yr.shape[-1]
    f = torch.fft.rfftfreq(T, 1 / SR, device=yr.device)
    w = torch.clamp((hi - f) / (hi - lo), 0, 1)
    w = torch.sin(w * torch.pi / 2) ** 2   # 低頻 1 → 高頻 0
    d = torch.fft.irfft(torch.fft.rfft(0.5 * (yv - yr), dim=-1) * w, T, dim=-1)
    return yr + d


def load_res(device):
    return load_yaml_model(RES_CKPT, RES_YAML, device)


def run_window(model, x):
    """x：顯示卡上的 [2, T]（44.1 kHz）→ [軌數, 2, T]"""
    import torch
    T = x.shape[-1]
    with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
        y = model(x[None])
    y = y.float().reshape(-1, 2, y.shape[-1])
    if y.shape[-1] < T:
        y = torch.nn.functional.pad(y, (0, T - y.shape[-1]))
    return y[..., :T]


# 人聲後處理（2026-11-22：人聲分離出來會很粗糙，很密的日系流行最明顯）：
# ① 粗糙＝分出來的人聲在很短的時間裡忽大忽小（每一格頻率各自亂跳的「顆粒」）→ 人聲佔原音的比例（遮罩）在時間上抹平
#   約 60 ms、頻率上 3 格；② 間奏、沒唱的地方，人聲那一路只剩混進來的樂器 → 人聲佔比很低（< −24 dB，約 0.25 秒平均）時
#   關小到 15%。拿掉的部分自動留在樂器那一路（調音台是用「原音−人聲」算樂器），加起來還是原音，不會少聲音。
#   在 44.1 kHz、整個視窗（4／9 秒）上算：前後都有上下文，接縫不會有怪聲。VOX_CLEAN=0 關掉（比較用）
CLEAN = os.environ.get("VOX_CLEAN", "1") != "0"
# 有把握才拉（2026-12-01：人聲殘渣還是不少）：
# ① 每一格（頻率×時間）看人聲佔原音多少（遮罩）：佔很多＝確定是人聲 → 整個拉出來；佔很少＝拿不準（多半是混進來的樂器）
#   → 留在原本的混音裡（調音台用「原音−人聲」算樂器，留下的不會不見，只是不被搬走）。門檻照調音台的分離強度
#   （vox_profile.json 的 "sep"：強、中、弱），取代以前的 β 整體打折（β 會把確定的人聲也留一半在樂器那路 → 重影）
# ② 兩個模型都說是人聲才算：900 Hz 以上取兩個模型的遮罩較小的（500 Hz 以下照舊平均＝厚度）
# ③ 沒唱時關到 3%（以前 15%）、人聲 50 Hz 以下拿掉、90 Hz 以上照常（只會是大鼓、貝斯混進來的）
# 離線比對（一首流行歌，跟長視窗離線分離比；以前的「弱」β 0.45 → 現在的「弱」）：沒唱時殘渣 −43 → −67 dB、
# 唱的時候混進的樂器 −29.6 → −31.4 dB、人聲留在樂器那路 −4.9 → −9.3 dB（三樣都比較好）
SEP_CONF = [(0.20, 0.45), (0.35, 0.70), (0.50, 0.85)]   # 強、中、弱：遮罩低於前者＝不拉、高於後者＝整個拉
GATE_FLOOR = 0.03


def refine(vs, x, conf=SEP_CONF[0]):
    """vs：同一個視窗、各模型分出來的人聲 [[2, T]]（第一個為主）、x：原音 [2, T]（44.1 kHz、顯示卡上）→ 人聲 [2, T]"""
    import torch
    import torch.nn.functional as F
    n = x.shape[-1]
    with torch.inference_mode():
        win = torch.hann_window(2048, device=x.device)
        X = torch.stft(x, 2048, 512, window=win, return_complex=True)
        ax = X.abs()
        Ms = [(torch.stft(v, 2048, 512, window=win, return_complex=True).abs() / (ax + 1e-6)).clamp(0, 1) for v in vs]
        f = torch.fft.rfftfreq(2048, 1 / SR, device=x.device)[None, :, None]
        if len(Ms) > 1:   # ②
            st = torch.stack(Ms)
            lo = torch.sin(((900 - f) / 400).clamp(0, 1) * torch.pi / 2) ** 2   # 500 Hz 以下 1、900 以上 0
            M = lo * st.mean(0) + (1 - lo) * st.min(0).values
        else:
            M = Ms[0]
        # 抹平（粗糙的顆粒：見上面）：頻率 3 格、時間約 58 ms
        M = F.avg_pool2d(M[None], (3, 5), 1, (1, 2), count_include_pad=False)[0]
        # 有沒有在唱：200 Hz～8 kHz 人聲佔比（約 0.25 秒平均）< −24 dB 時關到 GATE_FLOOR（③）
        band = ((f > 200) & (f < 8000)).float()
        r = ((M * ax) ** 2 * band).sum((0, 1)) / ((ax ** 2 * band).sum((0, 1)) + 1e-9)
        r = F.avg_pool1d(r[None, None], 21, 1, 10, count_include_pad=False)[0, 0]
        g = ((10 * torch.log10(r + 1e-9) + 24) / 8).clamp(0, 1) * (1 - GATE_FLOOR) + GATE_FLOOR
        a, b = conf   # ①：平滑的門檻（smoothstep），之後再抹平一次，不會一格一格跳
        c = ((M - a) / (b - a)).clamp(0, 1)
        M = M * c * c * (3 - 2 * c)
        M = F.avg_pool2d(M[None], (3, 3), 1, (1, 1), count_include_pad=False)[0]
        hp = ((f - 50) / 40).clamp(0, 1)   # ③
        return torch.istft(M * hp * g[None, None, :] * X, 2048, 512, window=win, length=n)


# ---------------------------------------------------------------- 跟分離度外掛連線（共用記憶體，欄位見 sep.cpp 的 kAiName）
# 每次算：viperx 最近 4 秒、SW 最近 10 秒；每 1 秒算一次、往後多看 0.85 秒、接縫淡入淡出 30 ms。
# 離線模擬（跟 MSST 標準做法 13.35 秒一塊比，2026-11-09）：SW 看 6 秒、往後 0.5 → 鼓 13.7、貝斯 11.1 dB；
# 10 秒、往後 1.0 → 鼓 18.3、貝斯 15.3 dB（往後多看最有用）。人聲：viperx 20.5、SW 17.1、平均 21.5 dB。
# 外掛那邊整條晚 2.5 秒（調音台 VOX_AI_DELAY）＝1＋0.75＋算的時間（兩個一起約 0.45 秒）＋餘裕約 0.3 秒
# （第 1 版看 10 秒、往後 0.85：352.8 kHz 平均 0.5、最慢 0.6 秒，期限只有 0.67 → 顯示卡一忙就來不及）
# 2026-12-05（讓人聲模型多看一點、往後多看）：人聲兩個模型 4 → 8 秒、往後看 0.75 → 1 秒，整條晚 2.5 → 3 秒
# （期限＝3−1−1＝1 秒，算的時間約 0.5–0.6 秒）。離線比對（一首流行歌，強）：沒唱時殘渣 −44.0 → −55.6 dB、唱的時候混進的樂器
# −21.4 → −22.1 dB、人聲沒拉出來的不變。只多看 viperx 才有大差（Resurrection 8 秒＋viperx 4 秒只有 −48.2）；
# 往後看 1.25 秒跟 1 秒一樣；Resurrection 12 秒再好約 0.5 dB，但 352.8 kHz 時共用記憶體只放得下約 11.9 秒，不用。
# 開舞台（三個模型一起）時 viperx 用 4 秒（不然約 0.75 秒太緊）；某一次算超過期限的 85% → 人聲模型先改回 4 秒一分鐘
WIN_RES, WIN_V1, WIN_SW, HOP, LOOK, XF = 8.0, 8.0, 9.0, 1.0, 1.0, 0.03
WIN_SHORT = 4.0
# 取樣率轉換用比較長的濾波器（2026-11-14）：預設的在 17 kHz 以上不準（來回一趟 18 kHz −1.4 dB、20 kHz −4.9 dB，
# 最高音沒有跟著樂器搬走）；這組到 19 kHz 誤差 −121 dB 以下，每一段只多花約 5 毫秒
RS = dict(lowpass_filter_width=64, rolloff=0.9475937167399596, resampling_method="sinc_interp_kaiser", beta=14.769656459379492)
if os.environ.get("VOX_RS") == "0":  # 對照測試用：換回預設的轉換
    RS = {}
CAP_MAX, HDR, RINGS = 1 << 22, 256, 6  # 環：原音、人聲、鼓、貝斯、吉他、鋼琴
STEM_RINGS = (("drums", 2), ("bass", 3), ("guitar", 4), ("piano", 5))
LOG = os.path.join(HERE, "vox_ai.log")


def log(msg):
    import time
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 200_000:
            os.replace(LOG, LOG + ".old")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%m/%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def open_shm(local=False):
    """打開外掛建的共用記憶體（不自己建；平常只找音效程序建的 Global，local＝測試用）→ (欄位, [6 個環], 名稱, 控制碼)"""
    import ctypes
    import numpy as np
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenFileMappingW.restype = ctypes.c_void_p
    k.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.MapViewOfFile.restype = ctypes.c_void_p
    k.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
    name = r"Local\HPTunerVoxAI2" if local else r"Global\HPTunerVoxAI2"
    h = k.OpenFileMappingW(0x000F001F, False, name)  # FILE_MAP_ALL_ACCESS
    if not h:
        return None
    p = k.MapViewOfFile(h, 0x000F001F, 0, 0, HDR + CAP_MAX * 8 * RINGS)
    if not p:
        k.CloseHandle(ctypes.c_void_p(h))
        return None
    hdr = (ctypes.c_int64 * 32).from_address(p)
    rings = [np.ctypeslib.as_array((ctypes.c_float * (CAP_MAX * 2)).from_address(p + HDR + CAP_MAX * 8 * i)).reshape(-1, 2)
             for i in range(RINGS)]
    return hdr, rings, name, (h, p)


def close_shm(shm):
    import ctypes
    k = ctypes.WinDLL("kernel32")
    k.UnmapViewOfFile.argtypes = k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.UnmapViewOfFile(shm[3][1])
    k.CloseHandle(shm[3][0])


def ring_read(ring, a, b, cap):
    """環的 [a, b)（b－a ≤ cap）→ [2, b－a]（整段複製，352.8 kHz 時比一個一個挑快很多）"""
    import numpy as np
    i, n = a & (cap - 1), b - a
    if i + n <= cap:
        return ring[i:i + n].T.copy()
    return np.concatenate([ring[i:cap], ring[:i + n - cap]]).T.copy()


def ring_write(ring, a, data, cap):
    """data [n, 2] 寫到環的 a 開始"""
    i, n = a & (cap - 1), len(data)
    k = min(n, cap - i)
    ring[i:i + k] = data[:k]
    if k < n:
        ring[:n - k] = data[k:]


def parent_alive(pid):
    import ctypes
    if not pid:
        return True
    k = ctypes.WinDLL("kernel32")
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def serve(parent=0, local=False):
    import ctypes
    import json
    import math
    import struct
    import time
    import numpy as np
    import torch
    import torchaudio.functional as AF
    k = ctypes.WinDLL("kernel32")
    k.CreateMutexW(None, False, r"Local\HPTunerVoxAIServer" + ("Test" if local else ""))  # 測試的不擋正在用的
    if ctypes.GetLastError() == 183:  # 已經有一個在跑
        return
    k.GetTickCount64.restype = ctypes.c_uint64
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    t0 = time.perf_counter()
    v1 = sw = res = None
    for name, path, load in (("viperx", CKPT, load_model), ("SW 6 軌", SW_CKPT, load_sw), ("Resurrection", RES_CKPT, load_res)):
        if not os.path.exists(path):
            continue
        try:
            m = load(dev)
        except Exception as ex:  # 少套件、檔案壞掉：另一個照用
            log(f"{name} 載入失敗：{ex!r}")
            continue
        if path == CKPT:
            v1 = m
        elif path == SW_CKPT:
            sw = m
        else:
            res = m
    if v1 is None and sw is None and res is None:
        log("沒有可以用的模型，結束")
        return
    log(f"模型載入 {time.perf_counter() - t0:.1f} 秒（{dev}；" + "、".join(n for n, m in (("viperx", v1), ("SW 6 軌", sw),
                                                                               ("Resurrection", res)) if m) + "）")
    prof, prof_t, status_t, used, sep = "std", 0.0, 0.0, "", 0
    arch = {}   # 給「現在播放」：每個模型的架構、參數量
    for name, m, w in (("viperx BS-RoFormer ep317", v1, WIN_V1), ("BS-RoFormer SW 6 軌", sw, WIN_SW),
                       ("unwa BS-RoFormer Resurrection", res, WIN_RES)):
        if m is not None:
            try:
                arch[name] = {"params_m": round(sum(p.numel() for p in m.parameters()) / 1e6, 1), "window_s": w,
                              "depth": len(getattr(m, "layers", [])) or None,
                              "stems": int(getattr(m, "num_stems", 1) or 1)}
            except Exception:
                arch[name] = {"window_s": w}
    # 顯示卡排程優先權調高（2026-11-14）：這個程式沒有視窗，Windows／NVIDIA 把它當「背景應用程式」——
    # NVIDIA App 的「GPU 應用程式優先順序」設成前景優先時，前景在用顯示卡的話背景只分到約 10%。
    # 這裡每秒有期限（來不及＝樂器分離斷掉），用量又小（每秒約 0.4 秒），所以要求系統優先排它（OBS 也是這樣做）
    try:
        g = ctypes.WinDLL("gdi32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        g.D3DKMTSetProcessSchedulingPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_int]
        g.D3DKMTSetProcessSchedulingPriorityClass.restype = ctypes.c_long
        st = g.D3DKMTSetProcessSchedulingPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 4)  # 4＝高（5＝即時，留給桌面）
        log("顯示卡優先權：高" if st == 0 else f"顯示卡優先權調不了（{st & 0xffffffff:#x}），照一般的排")
    except Exception as ex:
        log(f"顯示卡優先權調不了：{ex!r}")
    shm, gen, po, last_check, idle, stem_on, late_log = None, None, None, 0.0, None, False, 0.0
    stats, stats_t = (0, 0.0, 0.0), time.perf_counter()
    slow_until = 0.0
    tails = {}
    while True:
        now = time.perf_counter()
        if now - last_check > 2:
            last_check = now
            if not parent_alive(parent):
                log("調音台關了，結束")
                return
        if shm is None:
            shm = open_shm(local)
            if shm is None:
                time.sleep(0.5)
                continue
            log(f"連上外掛（{shm[2]}）")
        hdr, rings = shm[0], shm[1]
        tick = k.GetTickCount64()
        hdr[9] = tick  # 心跳
        hdr[13] = 1 if sw is not None else 0  # 能不能分樂器
        if struct.pack("<q", hdr[0])[:4] != b"HVA2" or not hdr[2]:
            idle = idle or now
            if now - idle > 5:  # 沒有外掛在寫：放掉重新找（音效程序重開、換設定後可能是新的一份）
                hdr = rings = None
                close_shm(shm)
                shm, gen, idle = None, None, None
                continue
            time.sleep(0.05)
            continue
        idle = None
        if hdr[1] != gen:  # 外掛重開（取樣率、延遲變了）
            gen = hdr[1]
            fs = struct.unpack("<d", struct.pack("<q", hdr[3]))[0]
            cap, delay = int(hdr[4]), int(hdr[5])
            ifs = int(round(fs))
            hop, look, xf = int(HOP * fs), int(LOOK * fs), int(XF * fs)
            po, stem_on = None, False
            log(f"外掛：{ifs} Hz、延遲 {delay / fs:.2f} 秒")
            # 重新開始播放（音效程序重開了這一串處理）：顯示卡可能閒到降頻 → 趁等第一段聲音（約 1.9 秒）先暖機，
            # 第一次算才來得及（不然「準備好才出聲」會把歌的前一秒多吃掉）
            try:
                for m in (v1, sw, res):
                    if m is not None:
                        run_window(m, torch.zeros(2, SR, device=dev))
                if CLEAN:  # 人聲後處理第一次用（顯示卡的 FFT 準備）要好幾秒：一起暖機
                    z = torch.zeros(2, SR, device=dev)
                    refine([z, z], z)
                if ifs != SR:  # 取樣率轉換第一次用也要準備時間：一起暖機
                    AF.resample(torch.zeros(2, int(WIN_SW * fs), device=dev), ifs, SR, **RS)
                    AF.resample(torch.zeros(6, 2, SR + 1024, device=dev), SR, ifs, **RS)
            except Exception:
                pass
        want = sw is not None and tick - int(hdr[10]) < 3000  # 聽喇叭的舞台在用：樂器也要
        if now - prof_t > 1:  # 調音台指定的模式（跟著風格）：每秒看一次
            prof_t = now
            try:
                with open(PROFILE, encoding="utf-8") as f:
                    pj = json.load(f)
                prof = pj.get("vocal", "std")
                sep = min(max(int(pj.get("sep", 0)), 0), len(SEP_CONF) - 1)
            except (OSError, ValueError, TypeError):
                prof, sep = "std", 0
        clean = prof == "clean" and res is not None
        short = now < slow_until   # 剛剛差點來不及：人聲模型先用短視窗
        wr, wv = (WIN_SHORT, WIN_SHORT) if short else (WIN_RES, WIN_V1)
        if clean:   # 人聲用 Resurrection（低頻混 viperx 補厚度）；樂器要用時才跑 SW（三個一起：viperx 用短視窗）
            models = ([(res, wr)] + ([(v1, WIN_SHORT if want else wv)] if v1 is not None and BODY else [])
                      + ([(sw, WIN_SW)] if want else []))
        else:
            models = [(m, w) for m, w in ((v1, wv), (sw, WIN_SW)) if m is not None] or [(res, wr)]
        cur = "clean" if clean or (v1 is None and sw is None) else "std"
        inw = int(hdr[6])
        if po is None or po + hop < inw - delay:  # 剛開始或跟不上 → 從現在需要的地方往後一點開始
            if po is not None and now - late_log > 30:
                late_log = now
                log("跟不上（顯示卡忙？）：跳到現在")
            po = max(0, inw - delay + int(0.5 * fs))
            tails, stem_on = {}, False
            hdr[8] = po
            hdr[7] = po
        if inw < po + hop + look:
            time.sleep(0.005)
            continue
        e = po + hop + look
        # 剛開始播（還沒有 4／10 秒的聲音）：只算已經有的（往上取整到 0.5 秒，形狀不會太多種）→ 第一次算快很多
        q = int(0.5 * fs)
        wins = [(m, n if e >= n else min(n, -(-e // q) * q)) for m, n in ((m, int(w * fs)) for m, w in models)]
        s = e - max(n for _m, n in wins)
        if s < inw - cap:  # 原音已經被蓋掉（停太久）
            po = None
            continue
        t_hop = time.perf_counter()
        x = ring_read(rings[0], max(s, 0), e, cap)
        if s < 0:
            x = np.concatenate([np.zeros((2, -s), np.float32), x], 1)
        try:
            xt = torch.from_numpy(x).to(dev)
            def cut(y, n):
                a = po - (e - n)  # 這一段在視窗裡從哪裡開始（原本的取樣率）
                if ifs != SR:  # 只把這一段（前後多留一點給濾波器）轉回原本的取樣率
                    g = math.gcd(SR, ifs)
                    q, r = SR // g, ifs // g  # 44.1 kHz 的 q 個樣本＝原本的 r 個
                    c = max(0, (a * SR // ifs - 256) // q * q)
                    d = min(y.shape[-1], ((a + hop + xf) * SR // ifs + 256 + q - 1) // q * q)
                    y = AF.resample(y[..., c:d], SR, ifs, **RS)
                    a -= c // q * r
                y = y[..., a:a + hop + xf]
                if y.shape[-1] < hop + xf:
                    y = torch.nn.functional.pad(y, (0, hop + xf - y.shape[-1]))
                return y.cpu().numpy()
            raw = {}   # 每個模型：(輸出 [軌數, 2, T]、視窗長度（原本的取樣率）、視窗的原音（44.1 kHz）)
            for m, n in wins:
                xm = xt[:, xt.shape[1] - n:]
                if ifs != SR:
                    xm = AF.resample(xm, ifs, SR, **RS)
                raw["v1" if m is v1 else "res" if m is res else "sw"] = (run_window(m, xm), n, xm)
            # 人聲：少殘渣＝Resurrection（＋viperx）、標準＝viperx＋SW 的人聲。視窗都對齊在最後（SW 的比較長：取同樣的最後 4 秒），
            # 在最短的視窗上一起處理（refine：有把握才拉、兩個模型取小、沒唱時關乾淨）
            keys = [k for k in (("res", "v1") if clean else ("v1", "sw", "res")) if k in raw]
            kL = min(keys, key=lambda k: raw[k][2].shape[-1])
            L, nL = raw[kL][2].shape[-1], raw[kL][1]
            ests = [raw[k][0][SW_STEMS.index("vocals") if k == "sw" else 0][..., -L:] for k in keys]
            if CLEAN:
                voc = refine(ests, raw[kL][2], SEP_CONF[sep])
            elif clean and len(ests) > 1:
                voc = body_blend(ests[0][None], ests[1][None])[0]
            else:
                voc = sum(ests) / len(ests)
            outs = {1: cut(voc[None], nL)[0]}
            if want:
                y = cut(raw["sw"][0], raw["sw"][1])
                for name, ring in STEM_RINGS:
                    outs[ring] = y[SW_STEMS.index(name)]
        except Exception as ex:  # 顯示卡記憶體不夠之類：這一段讓外掛用 DSP
            log(f"算不出來：{ex!r}")
            po = None
            time.sleep(0.5)
            continue
        for ring, y in outs.items():
            seg = y.T.copy()
            if ring in tails:
                r = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
                seg[:xf] = tails[ring] * (1 - r) + seg[:xf] * r
            outs[ring] = seg
        if int(hdr[1]) != gen:
            continue
        ring_write(rings[1], po, outs[1][:hop], cap)
        if want:
            if not stem_on:  # 剛開始要樂器：從這一段開始算數
                hdr[12] = po
                hdr[11] = po
                stem_on = True
            for _name, ring in STEM_RINGS:
                ring_write(rings[ring], po, outs[ring][:hop], cap)
        else:
            stem_on = False
        dt = time.perf_counter() - t_hop
        budget = delay / fs - HOP - LOOK   # 這一段最晚要在這麼久之內算完
        if dt > 0.85 * budget and not short:
            slow_until = now + 60
            log(f"這次算了 {dt * 1000:.0f} ms（期限 {budget * 1000:.0f} ms）：人聲模型先用 {WIN_SHORT:g} 秒視窗一分鐘")
        stats = (stats[0] + 1, stats[1] + dt, max(stats[2], dt))
        if now - stats_t > float(os.environ.get("VOX_AI_STATS", 60)):  # 每分鐘記一次：每次算花多久（要小於往後多看＋延遲的餘裕，約 0.6 秒）
            log(f"每次算平均 {stats[1] / stats[0] * 1000:.0f} ms、最慢 {stats[2] * 1000:.0f} ms"
                + ("（含樂器）" if want else ""))
            stats, stats_t = (0, 0.0, 0.0), now
        tails = {ring: seg[hop:hop + xf].copy() for ring, seg in outs.items()}
        if cur != used:
            used = cur
            log("人聲模型：" + MODEL_NAMES[cur])
        if now - status_t > 2:  # 給調音台顯示：現在用的模型、每次算多久
            status_t = now
            try:
                with open(STATUS + ".tmp", "w", encoding="utf-8") as f:
                    json.dump({"model": cur, "name": MODEL_NAMES[cur], "ms": round(dt * 1000), "rate": ifs, "stems": bool(want),
                               "arch": arch, "hop_s": HOP, "look_s": LOOK, "xf_s": XF, "device": torch.cuda.get_device_name(0)
                               if dev.type == "cuda" else "CPU", "fp16": dev.type == "cuda", "running": [n for n, mm in (
                                   ("viperx BS-RoFormer ep317", v1), ("BS-RoFormer SW 6 軌", sw),
                                   ("unwa BS-RoFormer Resurrection", res)) if any(mm is x for x, _w in models)],
                               "clean_post": CLEAN, "sep": sep, "conf": list(SEP_CONF[sep]), "t": time.time(), "models": [n for n, m in (("viperx", v1), ("SW", sw),
                                                                                            ("Resurrection", res)) if m]},
                              f, ensure_ascii=False)
                os.replace(STATUS + ".tmp", STATUS)
            except OSError:
                pass
        hdr[8] = po + hop  # 寫好資料之後才公布（x86 的寫入照順序）
        if want:
            hdr[11] = po + hop
        po += hop


if __name__ == "__main__":
    if "--serve" in sys.argv:
        pid = int(sys.argv[sys.argv.index("--parent") + 1]) if "--parent" in sys.argv else 0
        try:
            serve(pid, "--local" in sys.argv)
        except Exception as ex:
            log(f"結束：{ex!r}")
            raise
