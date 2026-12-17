"""Montaje del video de capacitación: cuadros grabados + narración + rótulos → MP4, SRT y notas de capítulos.

Uso:  python3 montar.py <trabajo> <salida>
  <trabajo>/frames/<escena>/   cuadros y log.json de grabar.js
  <trabajo>/audio/             <beat>.wav y duraciones.json de voz.py
  <trabajo>/fuentes/           CC Manrope (instancias estáticas de la Manrope del sistema, licencia OFL)
  <salida>/                    CONTA-BALLEZA_Capacitacion_Operativa.mp4 · .srt · marcas.json

Lienzo 1920×1080: arriba la pantalla real (1920×936); abajo una banda con quién actúa, la sesión (rol y usuario),
la empresa, el periodo y la fecha operativa, y el subtítulo. Los avisos «IA simulada», «Disparo manual de la demo»,
«Excepción», «Pausa» y «Corte» se rotulan sobre la pantalla en el tiempo en que aplican.
"""
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

AQUI = Path(__file__).parent
FPS = 30
W, H, HP = 1920, 1080, 936
NOMBRE = "CONTA-BALLEZA_Capacitacion_Operativa"

COLOR = {  # &HBBGGRR
    "Auxiliar": "&H9B5C1D&", "Sistema": "&H7A6752&", "IA": "&HA8216B&", "Contador": "&H5C6E0E&",
    "Fiscalista": "&H00588A&", "Socio": "&H195E7E&", "Dueño": "&H554133&",
}
BANDERAS = {
    "ia": ("IA SIMULADA · proveedor de prueba, sin modelo real", "&HA8216B&"),
    "manual": ("DISPARO MANUAL DE LA DEMO · en producción lo corre el programador de las 06:00", "&H00588A&"),
    "excepcion": ("EXCEPCIÓN · movimiento sin evidencia: se aclara, no se aplica", "&H2B2BA1&"),
    "pausa": ("PAUSA · la propuesta preparada todavía no afecta saldos", "&H7E5E19&"),
    "publicado": ("EFECTO PUBLICADO · después de la validación individual", "&H5C6E0E&"),
    "corte": ("CORTE · los otros 11 seguimientos se documentan igual, uno por uno, fuera de cuadro", "&H7A6752&"),
}
ROLES_USUARIO = {"aux_norte": "auxiliar", "francisco": "socio", "contador": "contador", "fiscal": "fiscalista",
                 "dueno_cumbres": "dueño (portal)"}


def sh(*a):
    subprocess.run(a, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def ts_ass(t):
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def ts_srt(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def trozos(texto, maxc=132):
    """Divide el subtítulo en trozos de a lo más dos renglones (≈66 caracteres cada uno), por frases."""
    frases = re.split(r"(?<=[.:;?])\s+", texto)
    out, cur = [], ""
    for f in frases:
        if len(cur) + len(f) + 1 <= maxc:
            cur = (cur + " " + f).strip()
        else:
            if cur:
                out.append(cur)
            while len(f) > maxc:                      # frase muy larga: se corta en una coma o un espacio
                corte = max(f.rfind(", ", 0, maxc), f.rfind(" ", 0, maxc))
                out.append(f[:corte + 1].strip()); f = f[corte + 1:].strip()
            cur = f
    if cur:
        out.append(cur)
    return out


def renglones(t, maxl=68):
    if len(t) <= maxl:
        return [t]
    mitad = len(t) // 2
    izq, der = t.rfind(" ", 0, mitad + 8), t.find(" ", mitad - 8)
    corte = izq if abs(izq - mitad) <= abs(der - mitad) or der < 0 else der
    return [t[:corte].strip(), t[corte:].strip()]


def esc(t):
    return t.replace("{", "(").replace("}", ")")


def main():
    trabajo, salida = Path(sys.argv[1]), Path(sys.argv[2])
    salida.mkdir(parents=True, exist_ok=True)
    g = json.loads((AQUI / "guion.json").read_text(encoding="utf-8"))
    caps = {int(k): v for k, v in g["capitulos"].items()}
    tmp = trabajo / "montaje"
    tmp.mkdir(exist_ok=True)

    # ── 1. Video por escena: cuadros con su hora → 30 fps constantes, banda inferior
    clips, t_global, escenas = [], 0.0, []
    for e in g["escenas"]:
        d = trabajo / "frames" / e["id"]
        log = json.loads((d / "log.json").read_text())
        cuadros = log["cuadros"]
        if not cuadros:
            raise SystemExit(f"{e['id']}: sin cuadros")
        n = int(round((log["fin"] - log["inicio"]) * FPS))
        lista = []
        for i, (nom, t) in enumerate(cuadros):
            ini = log["inicio"] if i == 0 else t
            fin = cuadros[i + 1][1] if i + 1 < len(cuadros) else log["fin"]
            lista.append(f"file '{(d / nom).as_posix()}'\nduration {max(fin - ini, 0.001):.6f}")
        lista.append(f"file '{(d / cuadros[-1][0]).as_posix()}'")
        (tmp / f"{e['id']}.txt").write_text("\n".join(lista))
        clip = tmp / f"{e['id']}.mp4"
        sh("ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / f"{e['id']}.txt"),
           "-vf", f"scale={W}:{HP},fps={FPS},pad={W}:{H}:0:0:color=0x0B1F33,"
                  f"drawbox=x=0:y={HP}:w={W}:h=4:color=0x0E6E5C:t=fill,drawbox=x=1240:y={HP}:w=680:h=4:color=0xC9A24D:t=fill,"
                  f"drawbox=x=640:y={HP + 22}:w=2:h=104:color=0x2A4560:t=fill,format=yuv420p",
           "-frames:v", str(n), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-r", str(FPS), str(clip))
        escenas.append(dict(e=e, log=log, ini=t_global, dur=n / FPS))
        clips.append(clip)
        t_global += n / FPS
        print(f"{e['id']}: {n / FPS:6.1f} s · {len(cuadros)} cuadros")
    (tmp / "clips.txt").write_text("\n".join(f"file '{c.as_posix()}'" for c in clips))
    video = tmp / "video.mp4"
    sh("ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "clips.txt"), "-c", "copy", str(video))
    total = t_global

    # ── 2. Narración: cada tiempo en su lugar
    sr = None
    pistas = []
    for s in escenas:
        for bt in s["log"]["beats"]:
            with wave.open(str(trabajo / "audio" / f"{bt['id']}.wav")) as w:
                sr = sr or w.getframerate()
                datos = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            t = s["ini"] + (bt["t0"] - s["log"]["inicio"]) + 0.15
            pistas.append((t, datos, bt["id"]))
    mezcla = np.zeros(int((total + 1) * sr), dtype=np.int32)
    for t, datos, _ in pistas:
        i = int(t * sr)
        mezcla[i:i + len(datos)] += datos[: max(0, len(mezcla) - i)]
    mezcla = np.clip(mezcla, -32768, 32767).astype(np.int16)
    crudo = tmp / "narracion_cruda.wav"
    with wave.open(str(crudo), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(mezcla.tobytes())
    audio = tmp / "narracion.wav"
    sh("ffmpeg", "-y", "-loglevel", "error", "-i", str(crudo), "-af", "highpass=f=70,loudnorm=I=-16:TP=-1.5:LRA=7",
       "-ar", "48000", "-ac", "2", str(audio))

    # ── 3. Rótulos (ASS) y subtítulos (SRT)
    ass = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
        "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Sub,CC Manrope,33,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,4,0,0,0,1",
        "Style: Ctx,CC Manrope,21,&H00D9CFC4,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "Style: Cap,CC Manrope,21,&H004DA2C9,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,1,0,1,0,0,7,0,0,0,1",
        "Style: Chip,CC Manrope,25,&H00FFFFFF,&H00FFFFFF,&H005C6E0E,&H00000000,1,0,0,0,100,100,2,0,3,9,0,7,0,0,0,1",
        "Style: Flag,CC Manrope,25,&H00FFFFFF,&H00FFFFFF,&H005C6E0E,&H64000000,1,0,0,0,100,100,1,0,3,11,0,9,0,0,0,1",
        "Style: Titulo,CC Manrope,58,&H00FFFFFF,&H00FFFFFF,&H00331F0B,&H00000000,1,0,0,0,100,100,0,0,3,26,0,5,0,0,0,1",
        "Style: Aviso,CC Manrope,27,&H00102A3C,&H00FFFFFF,&H00DAF4FF,&H00000000,1,0,0,0,100,100,0,0,3,14,0,8,0,0,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    ev = lambda capa, a, b, est, txt: ass.append(f"Dialogue: {capa},{ts_ass(a)},{ts_ass(b)},{est},,0,0,0,,{txt}")
    srt, nsrt, marcas = [], 0, []
    cap_prev, ctx_prev = None, None
    for k, s in enumerate(escenas):
        e, log = s["e"], s["log"]
        fin_esc = s["ini"] + s["dur"]
        if e["cap"] != cap_prev:
            marcas.append(dict(capitulo=e["cap"], titulo=caps[e["cap"]], inicio=round(s["ini"], 2)))
            ev(5, s["ini"] + 0.1, s["ini"] + 2.9, "Titulo", r"{\pos(960,440)\fad(250,350)}" + esc(f"{e['cap']} · {caps[e['cap']]}"))
            cap_prev = e["cap"]
        tarjeta = e["servidor"] == "T"
        for j, bt in enumerate(log["beats"]):
            meta = next(x for x in e["beats"] if x["id"] == bt["id"])
            a = s["ini"] + (bt["t0"] - log["inicio"])
            b = s["ini"] + (log["beats"][j + 1]["t0"] - log["inicio"]) if j + 1 < len(log["beats"]) else fin_esc
            if j == 0:
                a = s["ini"]
            # banda: capítulo, actor, sesión, empresa, periodo
            ev(1, a, b, "Cap", r"{\pos(668,950)}" + esc(f"CAPÍTULO {e['cap']} · {caps[e['cap']].upper()}"))
            if not tarjeta:
                actor = meta["actor"]
                ev(1, a, b, "Chip", r"{\pos(36,952)\3c" + COLOR[actor] + "}" + esc(actor.upper()))
                periodo = meta.get("periodo") or e.get("periodo_ruta") or e["periodo"]
                ev(1, a, b, "Ctx", r"{\pos(36,1000)}" + esc(f"Sesión: {ROLES_USUARIO[e['usuario']]} · {e['usuario']}"))
                ev(1, a, b, "Ctx", r"{\pos(36,1026)}" + esc(f"{e['empresa']} · {e['rfc']}"))
                ev(1, a, b, "Ctx", r"{\pos(36,1052)}" + esc(f"Periodo: {periodo} · Hoy: {e['hoy']}"))
                ctx = (e["empresa"], periodo, e["hoy"])
                if ctx_prev and ctx != ctx_prev:
                    cambio = []
                    if ctx[0] != ctx_prev[0]:
                        cambio.append(f"empresa: {e['empresa']}")
                    if ctx[1] != ctx_prev[1]:
                        cambio.append(f"periodo en pantalla: {periodo}")
                    if ctx[2] != ctx_prev[2]:
                        cambio.append(f"hoy: {e['hoy']}")
                    ev(4, a, min(a + 5.5, b + 2), "Aviso", r"{\pos(960,78)\fad(200,300)}" + esc("CAMBIO · " + " · ".join(cambio)))
                ctx_prev = ctx
            else:
                ev(1, a, b, "Chip", r"{\pos(36,952)\3c&H331F0B&}" + "CONT CAPITAL")
                ev(1, a, b, "Ctx", r"{\pos(36,1000)}" + "Capacitación operativa")
                ev(1, a, b, "Ctx", r"{\pos(36,1026)}" + "Instancia local · datos sintéticos")
            banderas = [f for f in BANDERAS if meta.get(f)] + (["publicado"] if bt["id"] == "s05_1" else [])
            for i, f in enumerate(banderas):
                txt, col = BANDERAS[f]
                ev(3, a, b, "Flag", r"{\pos(1896," + str(84 + 52 * i) + r")\3c" + col + "}" + esc(txt))
            # subtítulos repartidos por caracteres sobre la duración de la voz
            t_voz = a + 0.15 if j else s["ini"] + (bt["t0"] - log["inicio"]) + 0.15
            dur = bt["dur"]
            partes = trozos(meta["sub"])
            tot = sum(len(p) for p in partes)
            t = t_voz
            for p in partes:
                d = dur * len(p) / tot
                fin = min(t + d + (0.35 if p is partes[-1] else 0), b)
                ev(2, t, fin, "Sub", r"{\pos(668,1016)\an4}" + esc(r"\N".join(renglones(p))))
                nsrt += 1
                srt.append(f"{nsrt}\n{ts_srt(t)} --> {ts_srt(fin)}\n" + "\n".join(renglones(p)) + "\n")
                t += d
    (tmp / "rotulos.ass").write_text("\n".join(ass) + "\n", encoding="utf-8")
    (salida / f"{NOMBRE}.srt").write_text("\n".join(srt), encoding="utf-8")

    # ── 4. Capítulos como metadatos del MP4
    meta = [";FFMETADATA1", "title=CONT CAPITAL · Capacitación operativa del auxiliar", "language=spa"]
    for i, m in enumerate(marcas):
        fin = marcas[i + 1]["inicio"] if i + 1 < len(marcas) else total
        meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(m['inicio'] * 1000)}", f"END={int(fin * 1000)}",
                 f"title={m['capitulo']} · {m['titulo']}"]
    (tmp / "capitulos.txt").write_text("\n".join(meta) + "\n", encoding="utf-8")
    (salida / "marcas.json").write_text(json.dumps(dict(duracion=round(total, 2), capitulos=marcas), ensure_ascii=False, indent=1),
                                        encoding="utf-8")

    # ── 5. MP4 final: H.264 1920×1080 30 fps + AAC, rótulos quemados
    mp4 = salida / f"{NOMBRE}.mp4"
    fuentes = (trabajo / "fuentes").as_posix()
    sh("ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-i", str(audio), "-i", str(tmp / "capitulos.txt"),
       "-map", "0:v", "-map", "1:a", "-map_metadata", "2", "-map_chapters", "2",
       "-vf", f"ass={(tmp / 'rotulos.ass').as_posix()}:fontsdir={fuentes},fade=t=in:st=0:d=0.6,fade=t=out:st={total - 1.2:.2f}:d=1.2",
       "-af", f"afade=t=out:st={total - 1.2:.2f}:d=1.2",
       "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(FPS),
       "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-t", f"{total:.3f}", "-movflags", "+faststart",
       "-metadata:s:a:0", "language=spa", str(mp4))
    print(f"MP4: {mp4} · {total:.1f} s · {mp4.stat().st_size / 1e6:.1f} MB")
    for m in marcas:
        print(f"  {int(m['inicio'] // 60):02d}:{m['inicio'] % 60:05.2f}  {m['capitulo']} · {m['titulo']}")


if __name__ == "__main__":
    main()
