#!/usr/bin/env python3
"""Radares e eletropostos por estado para a edição loja (ArriveWith), do extrato do Brasil da Geofabrik.

Lê o .osm.pbf (pyosmium; só leitura, sem rede) e escreve, na pasta de saída:
  <UF>.json.gz   os radares (highway=speed_camera com maxspeed de 10 a 130) de dentro da caixa do
                 estado, no formato 2 do app: {"ver":2,"uf","gerado","n","fonte","r":[...]}, cada
                 item [id, lat, lon, limite, sentido|null, mão única|null, desenho da via|null]
  indice.json    data de geração, licença e, por estado, quantos radares, bytes e sha256
Com --estados, também a tabela das caixas dos estados (a mesma que o app embute em EstadosRadar).

Com --carregadores <pasta>, os eletropostos (amenity=charging_station, nós e vias; relações ficam de
fora) de dentro da caixa de cada estado, em <UF>.json.gz no formato
{"ver":1,"uf","gerado","n","fonte","elements":[{"id","lat","lon","tags"}]}: os elementos são os da
consulta do Overpass com "out center tags" (via: centro da caixa dela), só com as etiquetas que o
app lê (nome, operador, tomadas e potência, endereço, carro/bicicleta). O app (Carregadores.lerOsm)
lê os dois do mesmo jeito; o id ("n123", "w456") tira os repetidos de estados vizinhos.

O desenho da via é o mesmo que a edição pessoal monta a partir do Overpass (FonteRadares.montar,
montarVia, amostrar, juntar, rumoVia): a função montar() abaixo é a tradução linha a linha, e o
teste MontarParidadeTest (testPessoal) confere as duas com a mesma entrada (--elementos).

As caixas dos estados vêm das relações admin_level=4 com ISO3166-2=BR-XX do próprio extrato
(mínimo e máximo dos nós das vias de cada relação). Um radar entra no arquivo de todo estado cuja
caixa o contém (perto da divisa ele vem nos dois; o app junta sem repetir).

Dados: © OpenStreetMap contributors, licença ODbL (https://www.openstreetmap.org/copyright).

Uso:
  gerar_radares.py --pbf brazil-latest.osm.pbf --saida radares/ [--carregadores carregadores/] [--estados estados.json]
  gerar_radares.py --pbf ... --elementos amostra.json --caixa S,W,N,E   (só a entrada do teste)
"""
import argparse
import gzip
import hashlib
import json
import math
import os
import re
import sys
import time

FORMATO = 2
FORMATO_INDICE = 1
FONTE = "© OpenStreetMap contributors, ODbL (https://www.openstreetmap.org/copyright)"
PASSO_VIA = 60      # m entre os pontos guardados da via
VIA_LADO = 700      # m guardados de cada lado do radar
FORMATO_CARREGADORES = 1
# as etiquetas que Carregadores.lerOsm lê (as tomadas são as do mapa TOMADAS de lá)
TOMADAS = ("type2_combo", "chademo", "gb_dc", "type1_combo", "type2", "type2_cable", "type1", "gb_ac",
           "tesla_supercharger")
ETIQUETAS_CARREGADOR = {"name", "operator", "brand", "network", "motorcar", "bicycle", "scooter",
                        "addr:street", "addr:housenumber"} | {"socket:" + t for t in TOMADAS} \
    | {"socket:" + t + ":output" for t in TOMADAS}
UFS = ("AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO").split()


# ---------------------------------------------------------------- tradução do FonteRadares (Java)

def java_round(x):
    """Math.round(double) do Java: floor(x + 0,5) (o round do Python arredonda para o par)."""
    return int(math.floor(x + 0.5))


def numero(s):
    """"50", "50 km/h", "60;40" -> 50/60; -1 se não for número (FonteRadares.numero)."""
    if s is None:
        return -1
    b = ""
    for ch in s:
        if ch.isdigit() and ch.isascii():
            b += ch
        elif b:
            break
    if not b:
        return -1
    v = int(b)
    return v if v <= 2147483647 else -1


CARDEAIS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
_DOUBLE_JAVA = re.compile(r"[+-]?(NaN|Infinity|((\d+\.?\d*|\.\d+)([eE][+-]?\d+)?)[fFdD]?)$")


def sentido(s):
    """direction do OSM em graus; "forward"/"backward" e o resto: NaN (FonteRadares.sentido)."""
    if s is None or s == "":
        return math.nan
    t = s.strip()
    if _DOUBLE_JAVA.match(t):   # Double.parseDouble
        t2 = t.rstrip("fFdD")
        return float(t2.replace("Infinity", "inf"))
    for i, c in enumerate(CARDEAIS):
        if c.lower() == t.lower():
            return i * 22.5
    return math.nan


def metros(lat1, lon1, lat2, lon2):
    k = math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot((lon2 - lon1) * k * 111320.0, (lat2 - lat1) * 111320.0)


def prioridade(hw):
    tab = {"motorway": 10, "trunk": 9, "primary": 8, "secondary": 7, "tertiary": 6,
           "unclassified": 5, "residential": 4, "living_street": 3, "service": 2}
    if hw is None:
        return 0
    if hw in tab:
        return tab[hw]
    return 3 if hw.endswith("_link") else 0


def rumo_via(gm, i):
    a, b = max(0, i - 1), min(len(gm) - 1, i + 1)
    if a == b:
        return math.nan
    lat1, lon1 = gm[a]["lat"], gm[a]["lon"]
    lat2, lon2 = gm[b]["lat"], gm[b]["lon"]
    if metros(lat1, lon1, lat2, lon2) < 1:
        return math.nan
    k = math.cos(math.radians((lat1 + lat2) / 2))
    dx, dy = (lon2 - lon1) * k, lat2 - lat1
    return (math.degrees(math.atan2(dx, dy)) + 360) % 360


def amostrar(gm, i, d):
    lat0, lon0 = gm[i]["lat"], gm[i]["lon"]
    k = math.cos(math.radians(lat0))
    p = [(0, 0)]
    anda = ultimo = 0.0
    plat, plon = lat0, lon0
    j = i + d
    while 0 <= j < len(gm):
        lat, lon = gm[j]["lat"], gm[j]["lon"]
        anda += metros(plat, plon, lat, lon)
        if anda - ultimo >= PASSO_VIA:
            p.append((java_round((lon - lon0) * k * 111320.0), java_round((lat - lat0) * 111320.0)))
            ultimo = anda
        plat, plon = lat, lon
        if anda >= VIA_LADO:
            break
        j += d
    if len(p) < 2:
        return None
    return [v for par in p for v in par]


def juntar(atras, frente):
    if atras is None or len(atras) < 4:
        return None
    pares = len(atras) // 2 + (0 if frente is None else len(frente) // 2 - 1)
    if pares < 2:
        return None
    out = []
    for i in range(len(atras) - 2, -1, -2):
        out += [atras[i], atras[i + 1]]
    if frente is not None:
        for i in range(2, len(frente), 2):
            out += [frente[i], frente[i + 1]]
    return out


def radar(id_, lat, lon, limite, sent, mao, via):
    """Item do arquivo, como o Radares.guardar grava."""
    s = None if math.isnan(sent) else sent
    if via is None:
        return [id_, lat, lon, limite, s, None, None]
    return [id_, lat, lon, limite, s, 1 if mao else 0, via]


def montar_via(no, gm, i, mao_unica, sinal):
    rumo = rumo_via(gm, i)
    if math.isnan(rumo):
        return None
    t = no["tags"]
    sent = sentido(t.get("direction", ""))
    if not math.isnan(sent):
        d = t.get("direction", "").strip().lower()
        if d == "forward":
            sent = rumo
        elif d == "backward":
            sent = (rumo + 180) % 360
    elif mao_unica:
        sent = rumo if sinal > 0 else (rumo + 180) % 360
    atras = amostrar(gm, i, -sinal)
    frente = None if mao_unica else amostrar(gm, i, sinal)
    if atras is None:
        atras = amostrar(gm, i, sinal) if mao_unica else frente
        frente = None
    pts = juntar(atras, frente)
    return radar(no["id"], no["lat"], no["lon"], numero(t.get("maxspeed", "")), sent, mao_unica, pts)


def montar(elementos):
    """FonteRadares.montar: câmeras e, quando o OSM tem, a via de cada uma (a mais importante)."""
    nos = {}
    for o in elementos:
        if o.get("type") != "node":
            continue
        t = o.get("tags") or {}
        if t.get("highway") != "speed_camera":
            continue
        lim = numero(t.get("maxspeed", ""))
        if lim < 10 or lim > 130:
            continue
        nos[o["id"]] = o
    vias, prio_de = {}, {}
    for o in elementos:
        if o.get("type") != "way":
            continue
        t = o.get("tags")
        if t is None:
            continue
        prio = prioridade(t.get("highway", ""))
        if prio == 0:
            continue
        ns, gm = o.get("nodes"), o.get("geometry")
        if ns is None or gm is None or len(ns) < 2 or len(gm) != len(ns):
            continue
        mao = t.get("oneway", "").strip().lower()
        mao_unica = mao in ("yes", "1", "true", "-1")
        sinal = -1 if mao == "-1" else 1
        for i, id_ in enumerate(ns):
            no = nos.get(id_)
            if no is None:
                continue
            ant = prio_de.get(id_)
            if ant is not None and ant >= prio:
                continue
            r = montar_via(no, gm, i, mao_unica, sinal)
            if r is None:
                continue
            vias[id_] = r
            prio_de[id_] = prio
    fora = []
    for id_, o in nos.items():
        r = vias.get(id_)
        if r is None:
            t = o["tags"]
            r = radar(id_, o["lat"], o["lon"], numero(t.get("maxspeed", "")),
                      sentido(t.get("direction", "")), False, None)
        fora.append(r)
    return fora


# ---------------------------------------------------------------- leitura do extrato

def etiquetas_carregador(tags):
    return {t.k: t.v for t in tags if t.k in ETIQUETAS_CARREGADOR}


def ler_extrato(pbf, log, com_carregadores=False):
    """Câmeras, vias delas, caixas dos estados e (se pedido) eletropostos, em passadas só por ids
    (pouca memória): 5 passadas, mais 1 com os eletropostos."""
    import osmium

    t0 = time.time()
    cameras = {}
    carregadores = []        # nós prontos; as vias ganham lat/lon depois
    vias_carregador = []
    filtro = [("highway", "speed_camera")] + ([("amenity", "charging_station")] if com_carregadores else [])
    for n in osmium.FileProcessor(pbf, osmium.osm.NODE).with_filter(osmium.filter.TagFilter(*filtro)):
        if not n.location.valid():
            continue
        if n.tags.get("highway") == "speed_camera":
            cameras[n.id] = {"type": "node", "id": n.id, "lat": round(n.location.lat, 7),
                             "lon": round(n.location.lon, 7), "tags": {t.k: t.v for t in n.tags}}
        if com_carregadores and n.tags.get("amenity") == "charging_station":
            carregadores.append({"id": f"n{n.id}", "lat": round(n.location.lat, 7),
                                 "lon": round(n.location.lon, 7), "tags": etiquetas_carregador(n.tags)})
    log(f"{len(cameras)} câmeras, {len(carregadores)} eletropostos em nós ({time.time() - t0:.0f} s)")

    if com_carregadores:
        filtro_cg = osmium.filter.TagFilter(("amenity", "charging_station"))
        for o in osmium.FileProcessor(pbf, osmium.osm.WAY).with_filter(filtro_cg):
            vias_carregador.append({"id": f"w{o.id}", "nodes": [r.ref for r in o.nodes],
                                    "tags": etiquetas_carregador(o.tags)})
        log(f"{len(vias_carregador)} eletropostos em vias ({time.time() - t0:.0f} s)")

    vias = []
    for w in osmium.FileProcessor(pbf, osmium.osm.WAY).with_filter(osmium.filter.KeyFilter("highway")):
        ns = [r.ref for r in w.nodes]
        if any(x in cameras for x in ns):
            vias.append({"type": "way", "id": w.id, "nodes": ns,
                         "tags": {t.k: t.v for t in w.tags if t.k in ("highway", "oneway")}})
    log(f"{len(vias)} vias com câmera ({time.time() - t0:.0f} s)")

    membros = {}   # UF -> ids das vias da relação
    for r in osmium.FileProcessor(pbf, osmium.osm.RELATION).with_filter(osmium.filter.TagFilter(("admin_level", "4"))):
        iso = r.tags.get("ISO3166-2", "")
        if r.tags.get("boundary") != "administrative" or not iso.startswith("BR-"):
            continue
        uf = iso[3:]
        if uf in UFS:
            membros.setdefault(uf, set()).update(m.ref for m in r.members if m.type == "w")
    faltam = sorted(set(UFS) - set(membros))
    if faltam:
        sys.exit(f"estados sem relação no extrato: {faltam}")
    log(f"{len(membros)} estados ({time.time() - t0:.0f} s)")

    via_uf = {}
    for uf, ws in membros.items():
        for w in ws:
            via_uf.setdefault(w, []).append(uf)
    no_uf = {}
    for w in osmium.FileProcessor(pbf, osmium.osm.WAY).with_filter(osmium.filter.IdFilter(set(via_uf))):
        for n in w.nodes:
            for uf in via_uf.get(w.id, ()):
                lst = no_uf.setdefault(n.ref, [])
                if uf not in lst:
                    lst.append(uf)
    log(f"{len(no_uf)} nós das divisas ({time.time() - t0:.0f} s)")

    precisa = set(no_uf)
    for v in vias + vias_carregador:
        precisa.update(v["nodes"])
    pos = {}
    caixas = {uf: [90.0, 180.0, -90.0, -180.0] for uf in UFS}   # s, w, n, e
    for n in osmium.FileProcessor(pbf, osmium.osm.NODE).with_filter(osmium.filter.IdFilter(precisa)):
        if not n.location.valid():
            continue
        lat, lon = round(n.location.lat, 7), round(n.location.lon, 7)
        pos[n.id] = (lat, lon)
        for uf in no_uf.get(n.id, ()):
            c = caixas[uf]
            c[0], c[1], c[2], c[3] = min(c[0], lat), min(c[1], lon), max(c[2], lat), max(c[3], lon)
    log(f"{len(pos)} posições ({time.time() - t0:.0f} s)")

    elementos = list(cameras.values())
    for v in vias:
        if all(x in pos for x in v["nodes"]):   # via cortada pelo extrato: fica de fora (como sem via)
            v["geometry"] = [{"lat": pos[x][0], "lon": pos[x][1]} for x in v["nodes"]]
            elementos.append(v)
    for v in vias_carregador:
        pts = [pos[x] for x in v["nodes"] if x in pos]
        if not pts:
            continue
        # "out center" do Overpass: o centro da caixa da via
        lats, lons = [p[0] for p in pts], [p[1] for p in pts]
        carregadores.append({"id": v["id"], "lat": round((min(lats) + max(lats)) / 2, 7),
                             "lon": round((min(lons) + max(lons)) / 2, 7), "tags": v["tags"]})
    caixas = {uf: [math.floor(c[0] * 1000) / 1000, math.floor(c[1] * 1000) / 1000,
                   math.ceil(c[2] * 1000) / 1000, math.ceil(c[3] * 1000) / 1000]
              for uf, c in sorted(caixas.items())}
    return elementos, caixas, carregadores


# ---------------------------------------------------------------- saída

def dentro(c, lat, lon):
    return c[0] <= lat <= c[2] and c[1] <= lon <= c[3]


def arredondar(r):
    """Menos bytes: sentido com 2 casas (o filtro usa graus inteiros)."""
    if r[4] is not None:
        r[4] = round(r[4], 2)
    return r


def escrever(saida, radares, caixas, agora, log):
    os.makedirs(saida, exist_ok=True)
    indice = {"formato_indice": FORMATO_INDICE, "gerado": agora, "fonte": FONTE, "estados": {}}
    for uf, c in caixas.items():
        lista = sorted((r for r in radares if dentro(c, r[1], r[2])), key=lambda r: r[0])
        doc = {"ver": FORMATO, "uf": uf, "gerado": agora, "n": len(lista), "fonte": FONTE, "r": lista}
        bruto = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(bruto, compresslevel=9, mtime=0)
        with open(os.path.join(saida, uf + ".json.gz.tmp"), "wb") as f:
            f.write(gz)
        os.replace(os.path.join(saida, uf + ".json.gz.tmp"), os.path.join(saida, uf + ".json.gz"))
        indice["estados"][uf] = {"n": len(lista), "bytes": len(gz), "json_bytes": len(bruto),
                                 "sha256": hashlib.sha256(gz).hexdigest()}
        log(f"{uf}: {len(lista)} radares, {len(gz)} bytes ({len(bruto)} sem compactar)")
    with open(os.path.join(saida, "indice.json"), "w", encoding="utf-8") as f:
        json.dump(indice, f, ensure_ascii=False, indent=2)
        f.write("\n")


def escrever_carregadores(saida, carregadores, caixas, agora, log):
    os.makedirs(saida, exist_ok=True)
    indice = {"formato_indice": FORMATO_INDICE, "gerado": agora, "fonte": FONTE, "estados": {}}
    for uf, c in caixas.items():
        lista = sorted((e for e in carregadores if dentro(c, e["lat"], e["lon"])), key=lambda e: e["id"])
        doc = {"ver": FORMATO_CARREGADORES, "uf": uf, "gerado": agora, "n": len(lista), "fonte": FONTE,
               "elements": lista}
        bruto = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(bruto, compresslevel=9, mtime=0)
        with open(os.path.join(saida, uf + ".json.gz.tmp"), "wb") as f:
            f.write(gz)
        os.replace(os.path.join(saida, uf + ".json.gz.tmp"), os.path.join(saida, uf + ".json.gz"))
        indice["estados"][uf] = {"n": len(lista), "bytes": len(gz), "json_bytes": len(bruto),
                                 "sha256": hashlib.sha256(gz).hexdigest()}
        log(f"{uf}: {len(lista)} eletropostos, {len(gz)} bytes ({len(bruto)} sem compactar)")
    with open(os.path.join(saida, "indice.json"), "w", encoding="utf-8") as f:
        json.dump(indice, f, ensure_ascii=False, indent=2)
        f.write("\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pbf", required=True, help="extrato do Brasil (.osm.pbf, Geofabrik)")
    ap.add_argument("--saida", help="pasta dos <UF>.json.gz e do indice.json")
    ap.add_argument("--carregadores", help="pasta dos eletropostos (<UF>.json.gz e indice.json)")
    ap.add_argument("--estados", help="grava também a tabela das caixas dos estados (JSON)")
    ap.add_argument("--elementos", help="grava só os elementos (formato do Overpass) da --caixa")
    ap.add_argument("--caixa", help="S,W,N,E para --elementos")
    ap.add_argument("--agora", type=int, default=None, help="ms desde 1970 (testes)")
    a = ap.parse_args()
    if not a.saida and not a.elementos and not a.estados and not a.carregadores:
        ap.error("diga --saida, --carregadores, --estados ou --elementos")

    def log(m):
        print(m, file=sys.stderr, flush=True)

    elementos, caixas, carregadores = ler_extrato(a.pbf, log, com_carregadores=bool(a.carregadores))
    if len(caixas) != 27:
        sys.exit(f"esperava 27 estados, vieram {len(caixas)}")
    if a.estados:
        with open(a.estados, "w", encoding="utf-8") as f:
            json.dump(caixas, f, indent=1)
            f.write("\n")
    if a.elementos:
        s, w, n, e = (float(x) for x in a.caixa.split(","))
        cams = {o["id"] for o in elementos if o["type"] == "node" and s <= o["lat"] <= n and w <= o["lon"] <= e}
        sel = [o for o in elementos if (o["type"] == "node" and o["id"] in cams)
               or (o["type"] == "way" and any(x in cams for x in o["nodes"]))]
        with open(a.elementos, "w", encoding="utf-8") as f:
            json.dump({"elements": sel}, f, ensure_ascii=False, separators=(",", ":"))
        log(f"{len(sel)} elementos na caixa")
    agora = a.agora if a.agora is not None else int(time.time() * 1000)
    if a.carregadores:
        log(f"{len(carregadores)} eletropostos")
        escrever_carregadores(a.carregadores, carregadores, caixas, agora, log)
    if a.saida:
        radares = [arredondar(r) for r in montar(elementos)]
        log(f"{len(radares)} radares ({sum(1 for r in radares if r[6] is not None)} com via)")
        escrever(a.saida, radares, caixas, agora, log)


if __name__ == "__main__":
    main()
