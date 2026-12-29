"""Preparo do ABU: tudo o que se confere ANTES de abrir o navegador.

Lê a ordem, a pasta oficial do slot e a ficha; confere conta, SKU, aprovação, bloqueios,
legenda, horário, arquivos e disco. Nada aqui acessa a internet nem altera os arquivos oficiais.
"""
import hashlib
import json
import os
import re
import shutil
import struct
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BRASILIA = timezone(timedelta(hours=-3))  # sem horário de verão desde 2019
VIDEO, CAPA, FICHA, AUDITORIA = "VIDEO_OFICIAL.mp4", "CAPA.png", "FICHA_DO_SLOT.txt", "AUDITORIA_10_GATES.json"
INCLUSAO, REVISAO = "INCLUSAO", "REVISAO"
SEM_SKU = "SEM_SKU"  # na ordem: o produto não tem número; ficha, pasta e auditoria também não podem ter
NAO_ENVIADO = "NAO_ENVIADO"  # fechamento de tentativa que comprovadamente não criou rascunho
LIMITE_DESCRICAO = 4000
CORRECOES = {"descricao", "capa", "horario", "marcacoes", "verificacoes", "musica", "volume"}
MOJIBAKE = re.compile("[ÃÂâ][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc"
                      "\u2013-\u203a\u20ac\u2122]|[ð├┬\ufffd]")
PALAVRAS_COMUNS = {"para", "com", "sem", "tipo", "pecas", "peca", "unidades", "conjunto", "novo", "nova", "mais"}


class Recusa(Exception):
    """O item não pode seguir. `codigo` é o estado do relatório; `motivos` explica cada divergência."""

    def __init__(self, codigo, motivos, parada=False):
        self.codigo = codigo
        self.parada = parada  # True: para a conta inteira, não só este item
        self.motivos = [motivos] if isinstance(motivos, str) else list(motivos)
        super().__init__(f"{codigo}: " + "; ".join(self.motivos))


def ler_json(caminho):
    caminho = Path(caminho)
    return json.loads(caminho.read_text(encoding="utf-8")) if caminho.exists() else None


def gravar_json(caminho, dados):
    """Grava por inteiro ou não grava: uma queda de energia não deixa o arquivo pela metade."""
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temporario = caminho.with_suffix(".tmp")
    with open(temporario, "w", encoding="utf-8") as arquivo:
        json.dump(dados, arquivo, ensure_ascii=False, indent=2)
        arquivo.flush()
        os.fsync(arquivo.fileno())
    for tentativa in range(12):
        try:
            return os.replace(temporario, caminho)
        except PermissionError:  # no Windows, antivírus ou outra leitura podem segurar o arquivo por instantes
            if tentativa == 11:
                raise
            time.sleep(0.3)


def simples(texto):
    """Minúsculas e sem acento, para comparar textos."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", sem_acento).strip().lower()


def so_letras(texto):
    return re.sub(r"[^a-z0-9]", "", simples(texto))


def sku_normal(texto):
    """'SKU_061', '061_V4 — MASTER' e 61 viram '061'."""
    achado = re.match(r"\s*(?:SKU[\s_:-]*)?(\d{1,4})(?!\d)", str(texto or ""), re.I)
    return achado.group(1).zfill(3) if achado else None


def sku_do_item(sku, produto):
    """Produto sem número de SKU é identificado pelo nome, para valer nas mesmas conferências."""
    return sku_normal(sku) or f"SEM_SKU_{so_letras(produto)[:40]}"


def versao_normal(texto):
    achado = re.search(r"(?<![A-Za-z0-9])V(\d{1,2})(?!\d)", str(texto or ""), re.I)
    return f"V{int(achado.group(1))}" if achado else None


def sha256(caminho):
    resumo = hashlib.sha256()
    with open(caminho, "rb") as arquivo:
        while bloco := arquivo.read(1 << 20):
            resumo.update(bloco)
    return resumo.hexdigest()


# --- ficha do slot ----------------------------------------------------------
def ler_ficha(texto):
    """Aceita os quatro formatos em uso em dezembro de 2026 e janeiro de 2027."""
    texto = texto.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocos, atual = {"": []}, ""
    for linha in texto.split("\n"):
        titulo = re.fullmatch(r"\s*-{3}\s*(.+?)\s*-{3}\s*", linha)
        if titulo:
            atual = simples(titulo.group(1))
            if atual in blocos:
                raise Recusa("ERRO", f"A ficha repete o bloco {titulo.group(1)!r}")
            blocos[atual] = []
        else:
            blocos[atual].append(linha)

    def bloco(*comecos):
        achados = [linhas for nome, linhas in blocos.items() if nome.startswith(comecos)]
        if len(achados) != 1:
            raise Recusa("ERRO", f"A ficha tem {len(achados)} blocos {comecos[0]!r}; preciso de exatamente 1")
        return "\n".join(l.rstrip() for l in achados[0]).strip().strip("=").strip()

    campos = {}
    for linha in blocos[""]:
        if ":" in linha:
            nome, valor = linha.split(":", 1)
            nome = simples(nome)
            if nome in campos and campos[nome] != valor.strip():
                raise Recusa("ERRO", f"A ficha repete o campo {nome!r} com valores diferentes")
            campos[nome] = valor.strip()
    sku = campos.get("sku identificador") or campos.get("sku") or ""
    legenda = bloco("texto de publicacao", "legenda oficial")
    if any(nome.startswith("hashtags oficiais") for nome in blocos):
        hashtags = bloco("hashtags oficiais").split()
    else:  # formato novo: as hashtags são a última linha da própria legenda
        legenda, _, ultima = legenda.rpartition("\n")
        legenda, hashtags = legenda.strip(), ultima.split()
        if not all(h.startswith("#") for h in hashtags):
            raise Recusa("ERRO", "A ficha não traz a linha de hashtags")
    modo = campos.get("modo de entrega") or campos.get("modo")
    grade_web = modo == "GRADE_REGULAR_STUDIO_WEB" or "studio web (grade regular)" in simples(texto)
    return {
        "conta": campos.get("conta tiktok") or campos.get("conta") or "", "produto": campos.get("produto", ""),
        "modo": None if modo == "GRADE_REGULAR_STUDIO_WEB" else modo, "sku": sku_normal(sku),
        "versao": versao_normal(sku) or versao_normal(campos.get("versao / angulo") or campos.get("versao")),
        "data_slot": campos.get("data / slot") or campos.get("data alvo"),
        "legenda": legenda, "hashtags": hashtags,
        "grade_web": grade_web, "app": "alocacao_direta_app" in simples(texto)}


def montar_descricao(legenda, hashtags):
    return f"{legenda.strip()}\n\n{' '.join(hashtags)}"


# --- higiene do texto -------------------------------------------------------
def vigente(regra, dia):
    return (not regra.get("de") or date.fromisoformat(regra["de"]) <= dia) and (
        not regra.get("ate") or dia <= date.fromisoformat(regra["ate"]))


def identifica(legenda, produto):
    """O texto traz o termo principal do produto, ou pelo menos dois termos. Um termo solto não basta:
    'embaixo do tanque' não identifica um 'Armário de Tanque'."""
    termos = [t for t in re.findall(r"[a-z0-9]+", simples(produto)) if len(t) >= 4 and t not in PALAVRAS_COMUNS]
    termos = termos or re.findall(r"[a-z0-9]+", simples(produto))
    palavras = re.findall(r"[a-z0-9]+", simples(legenda))
    achados = {t for t in termos if any(p.startswith(t.rstrip("s") or t) for p in palavras)}
    return bool(termos) and (termos[0] in achados or len(achados) >= 2)


def higiene(legenda, hashtags, produto, regras, dia, exigir_produto=True):
    """Devolve os problemas encontrados; lista vazia quer dizer texto liberado. Nunca reescreve."""
    problemas = []
    texto = montar_descricao(legenda, hashtags)
    if not legenda.strip():
        problemas.append("legenda vazia")
    if "#" in legenda:
        problemas.append("hashtag dentro da frase da legenda")
    ruins = [h for h in hashtags if not re.fullmatch(r"#\w+", h)]
    if ruins:
        problemas.append(f"hashtag malformada: {' '.join(ruins)}")
    unicas = {h.lower() for h in hashtags}
    if len(hashtags) != 5 or len(unicas) != 5:
        problemas.append(f"são exigidas 5 hashtags diferentes; a ficha tem {len(hashtags)} ({len(unicas)} diferentes)")
    for regra in regras["hashtags_obrigatorias"]:
        if vigente(regra, dia) and regra["tag"].lower() not in unicas:
            problemas.append(f"falta a hashtag da campanha vigente {regra['tag']}")
    for regra in regras["hashtags_vedadas"]:
        if vigente(regra, dia) and regra["tag"].lower() in unicas:
            problemas.append(f"hashtag vedada {regra['tag']}")
    normal = simples(texto)
    for frase in regras["frases_vedadas"]:
        if re.search(rf"\b{re.escape(simples(frase))}\b", normal):
            problemas.append(f"frase vedada {frase!r}")
    for emoji in regras["emojis_vedados"]:
        if emoji in texto:
            problemas.append(f"emoji de campanha encerrada {emoji}")
    if MOJIBAKE.search(texto) or any(unicodedata.category(c) == "Cc" and c != "\n" for c in texto):
        problemas.append("caracteres corrompidos")
    if exigir_produto and not identifica(legenda, produto):
        problemas.append(f"a legenda não identifica o produto {produto!r}")
    # O TikTok conta como o JavaScript: emoji vale 2.
    if len(texto.encode("utf-16-le")) // 2 > LIMITE_DESCRICAO:
        problemas.append(f"texto acima de {LIMITE_DESCRICAO} caracteres")
    return problemas


# --- arquivos ---------------------------------------------------------------
def duracao_mp4(caminho):
    """Duração em segundos lida do cabeçalho (moov/mvhd), sem alterar nem converter o vídeo."""
    def caixas(arquivo, fim):
        while arquivo.tell() + 8 <= fim:
            inicio = arquivo.tell()
            tamanho, tipo = struct.unpack(">I4s", arquivo.read(8))
            if tamanho == 1:
                tamanho = struct.unpack(">Q", arquivo.read(8))[0]
            elif tamanho == 0:
                tamanho = fim - inicio
            if tamanho < 8 or inicio + tamanho > fim:
                return
            yield tipo, inicio + tamanho
            arquivo.seek(inicio + tamanho)

    segundos, tem_imagem = None, False
    try:
        with open(caminho, "rb") as arquivo:
            for tipo, fim in caixas(arquivo, os.path.getsize(caminho)):
                tem_imagem = tem_imagem or tipo == b"mdat"  # só conta se couber inteiro no arquivo
                if tipo != b"moov":
                    continue
                for interno, _ in caixas(arquivo, fim):
                    if interno != b"mvhd":
                        continue
                    versao = arquivo.read(4)[0]
                    arquivo.seek(16 if versao else 8, 1)
                    escala, duracao = struct.unpack(">IQ" if versao else ">II", arquivo.read(12 if versao else 8))
                    if escala and duracao:
                        segundos = round(duracao / escala, 3)
    except (struct.error, IndexError):
        pass
    if segundos and tem_imagem:
        return segundos
    raise Recusa("ERRO", f"{VIDEO} não é um MP4 completo")


def medidas_png(caminho):
    with open(caminho, "rb") as arquivo:
        inicio = arquivo.read(24)
        arquivo.seek(max(0, os.path.getsize(caminho) - 64))
        completo = b"IEND" in arquivo.read()
    if not completo or len(inicio) < 24 or inicio[:8] != b"\x89PNG\r\n\x1a\n" or inicio[12:16] != b"IHDR":
        raise Recusa("ERRO", f"{CAPA} não é um PNG completo")
    return struct.unpack(">II", inicio[16:24])


def conferir_disco(caminho, minimo_gib=10):
    livre = shutil.disk_usage(caminho).free / 2 ** 30
    if livre < minimo_gib:
        raise Recusa("DISCO_INSUFICIENTE", f"{livre:.2f} GiB livres; o mínimo é {minimo_gib} GiB", parada=True)
    return round(livre, 2)


# --- ordem ------------------------------------------------------------------
def ler_ordem(caminho, sha_esperado=None):
    bruto = Path(caminho).read_bytes()
    if sha_esperado is not None and hashlib.sha256(bruto).hexdigest() != sha_esperado.lower():
        raise Recusa("ERRO", "O arquivo da ordem mudou depois de ser autorizado")
    try:
        ordem = json.loads(bruto.decode("utf-8-sig"))
    except ValueError:
        raise Recusa("ERRO", "O arquivo da ordem não é um JSON válido")
    if not isinstance(ordem, dict):
        raise Recusa("ERRO", "O arquivo da ordem precisa conter um único item")
    return ordem


def hora_de_brasilia(texto):
    """Só aceita data e hora completas. Sem fuso, vale Brasília."""
    if not isinstance(texto, str) or not re.match(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d", texto):
        raise ValueError(texto)
    momento = datetime.fromisoformat(texto)
    return momento.astimezone(BRASILIA) if momento.tzinfo else momento.replace(tzinfo=BRASILIA)


def validar_ordem(ordem, contas):
    erros = []
    for campo in ("ordem_id", "tipo", "conta", "slot", "sku", "produto", "pasta", "modo"):
        if not isinstance(ordem.get(campo), str) or not ordem[campo].strip():
            erros.append(f"o campo {campo!r} é obrigatório e precisa ser texto")
    if not isinstance(ordem.get("elegibilidade"), dict):
        erros.append("falta o registro 'elegibilidade'")
    trechos = ordem.get("trecho_atual") or []
    if not all(isinstance(x, str) and len(so_letras(x)) >= 15 for x in ([trechos] if isinstance(trechos, str) else trechos)):
        erros.append("trecho_atual precisa ter pelo menos 15 letras do começo do texto do rascunho")
    if not isinstance(ordem.get("dispensa_48h") or "", str):
        erros.append("dispensa_48h precisa ser texto: quem autorizou e quando")
    for campo in ("correcoes", "dispensas"):
        if not isinstance(ordem.get(campo, []), list):
            erros.append(f"{campo} precisa ser uma lista")
    if erros:
        raise Recusa("ERRO", erros)
    if not re.fullmatch(r"\w[\w.-]{0,79}", ordem["ordem_id"]):
        erros.append("ordem_id só pode ter letras, números, ponto, hífen e sublinhado")
    if ordem["tipo"] not in (INCLUSAO, REVISAO):
        erros.append(f"tipo desconhecido {ordem['tipo']!r}")
    if ordem["conta"] not in contas:
        erros.append(f"conta desconhecida {ordem['conta']!r}")
    if ordem["modo"] not in ("PILOTO", "LOTE") or not isinstance(ordem.get("gravar"), bool):
        erros.append("modo precisa ser PILOTO ou LOTE, e gravar precisa ser true ou false")
    if not sku_normal(ordem["sku"]) and ordem["sku"] != SEM_SKU:
        erros.append(f"SKU inválido {ordem['sku']!r}")
    for campo in ("slot", "horario_alternativo"):
        if ordem.get(campo):
            try:
                hora_de_brasilia(ordem[campo])
            except (ValueError, OverflowError):
                erros.append(f"{campo} precisa ser data e hora, como 2027-01-03T18:00")
    correcoes = ordem.get("correcoes") or []
    if ordem["tipo"] == REVISAO:
        if not re.fullmatch(r"\d{10,20}", str(ordem.get("draft_id") or "")):
            erros.append("revisão exige o draft_id do rascunho")
        if "correcoes" not in ordem or not set(map(str, correcoes)) <= CORRECOES:
            erros.append(f"revisão exige a lista correcoes (vazia = só conferir), que aceita: {', '.join(sorted(CORRECOES))}")
    else:
        if ordem.get("draft_id"):
            erros.append("inclusão não pode ter draft_id; use REVISAO")
        if ordem.get("gravar") is False:
            erros.append("inclusão não tem simulação: sair sem salvar deixaria um envio pela metade. Use 'conferir'")
    eleg = ordem["elegibilidade"]
    for campo, nome in (("g0_liberado", "Gate 0 liberado"), ("estoque_ok", "estoque confirmado")):
        if eleg.get(campo) is not True:
            erros.append(f"a ordem não confirma: {nome}")
    for campo in ("aprovado_por", "aprovado_em", "fonte"):
        if not eleg.get(campo):
            erros.append(f"elegibilidade sem {campo!r}")
    substituta = ordem.get("legenda_aprovada")
    if substituta and not (isinstance(substituta, dict) and isinstance(substituta.get("texto"), str)
                           and isinstance(substituta.get("hashtags"), list)
                           and all(isinstance(h, str) for h in substituta["hashtags"]) and substituta.get("aprovado_em")):
        erros.append("legenda_aprovada precisa de texto, hashtags (lista) e aprovado_em")
    if erros:
        raise Recusa("ERRO", erros)


def conferir_bloqueios(sku, produto, ordem, regras):
    """Última barreira: as listas do titular valem mesmo que a ordem diga que o item está liberado.

    A dispensa é nominal: vale para um SKU, uma conta e uma lista."""
    motivos = []
    for lista in regras["bloqueios"]:
        skus, nomes = lista.get("skus", []), lista.get("produtos", [])
        # A lista é editada à mão: um erro de digitação não pode desligar o bloqueio em silêncio.
        if not (set(lista) <= {"motivo", "skus", "produtos", "sem_dispensa"} and lista.get("motivo")
                and isinstance(skus, list) and isinstance(nomes, list) and (skus or nomes)
                and all(re.fullmatch(r"\d{1,4}", str(s)) for s in skus)
                and all(isinstance(n, str) and so_letras(n) for n in nomes)):
            raise Recusa("ERRO", f"lista de bloqueio mal preenchida no config.json: {lista}", parada=True)
        if sku not in {sku_normal(s) for s in skus} and not any(so_letras(n) in so_letras(produto) for n in nomes):
            continue
        dispensado = not lista.get("sem_dispensa") and any(
            isinstance(d, dict) and sku_normal(d.get("sku")) == sku and d.get("conta") == ordem["conta"]
            and d.get("lista") == lista["motivo"] and isinstance(d.get("registro"), str) and d["registro"].strip()
            for d in ordem.get("dispensas") or [])
        if not dispensado:
            motivos.append(f"SKU {sku} está na lista {lista['motivo']!r}")
    return motivos


def janela(ordem, agora, minimo_minutos=20):
    """Devolve (horário a programar ou None, motivo). None quer dizer HORARIO_VENCIDO: salvar sem data."""
    limite = agora + timedelta(minutes=minimo_minutos)
    for campo in ("slot", "horario_alternativo"):
        if ordem.get(campo):
            momento = hora_de_brasilia(ordem[campo])
            if momento >= limite:
                return momento, campo
    return None, f"slot {ordem['slot']} já passou ou faltam menos de {minimo_minutos} minutos"


def ler_auditoria(pasta):
    caminho = pasta / AUDITORIA
    if not caminho.exists():
        return {}
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8-sig"))
    except ValueError:
        raise Recusa("ERRO", f"{AUDITORIA} ilegível")
    if not isinstance(dados, dict):
        raise Recusa("ERRO", f"{AUDITORIA} em formato inesperado")
    return dados


def avisos_do_slot(data_slot, slot):
    """A grade da ordem prevalece; a diferença só aparece no relatório."""
    dia = re.search(r"\bDia (\d{1,2})\b", data_slot or "", re.I)
    hora = re.search(r"(?<!\d)(\d{1,2})h(\d\d)(?!\d)", data_slot or "", re.I)
    if (dia and int(dia.group(1)) != slot.day) or (
            hora and (int(hora.group(1)), int(hora.group(2))) != (slot.hour, slot.minute)):
        return [f"a ficha indica {data_slot!r}, diferente do slot da ordem {slot:%d/%m %Hh%M}"]
    return []


def preparar(ordem, config, agora=None):
    """Confere tudo e devolve o plano do item. Qualquer divergência levanta Recusa, sem nada escrito."""
    agora = agora or datetime.now(BRASILIA)
    regras = config["regras"]
    validar_ordem(ordem, config["contas"])
    pasta = Path(ordem["pasta"]).resolve()  # vale o nome verdadeiro da pasta, não o de um atalho
    faltando = [n for n in (VIDEO, CAPA, FICHA) if not (pasta / n).is_file()]
    if faltando:
        raise Recusa("ERRO", f"Arquivos ausentes na pasta do slot: {', '.join(faltando)}")
    try:
        ficha = ler_ficha((pasta / FICHA).read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise Recusa("ERRO", f"{FICHA} não está em UTF-8")
    auditoria = ler_auditoria(pasta)
    sku, avisos, motivos = sku_normal(ordem["sku"]), [], []

    # Identidade: ordem, ficha, nome da pasta e auditoria precisam contar a mesma história.
    if ficha["conta"] != ordem["conta"]:
        motivos.append(f"a ficha é da conta {ficha['conta']!r}")
    if auditoria.get("account") and auditoria["account"] != ordem["conta"]:
        motivos.append(f"a auditoria é da conta {auditoria['account']!r}")
    na_pasta = re.search(r"SKU[_ -]*(\d{1,4})(?!\d)", pasta.name, re.I)
    fontes = {"ficha": ficha["sku"], "pasta": sku_normal(na_pasta.group(1)) if na_pasta else None,
              "auditoria": sku_normal(auditoria.get("sku"))}
    if not any(fontes.values()) and ordem["sku"] != SEM_SKU:
        motivos.append("nem a ficha, nem a pasta, nem a auditoria informam o SKU")
    motivos += [f"{onde} indica o SKU {valor}" for onde, valor in fontes.items() if valor and valor != sku]
    if simples(ficha["produto"]) != simples(ordem["produto"]):
        motivos.append(f"a ficha é do produto {ficha['produto']!r}")
    # As fichas mais novas não trazem versão; aí vale a do nome da pasta (..._V1, ..._V2).
    versao, do_pacote = versao_normal(ordem.get("versao")), ficha["versao"] or versao_normal(pasta.name)
    if do_pacote and versao != do_pacote:
        motivos.append(f"o pacote é da versão {do_pacote} e a ordem pede {ordem.get('versao') or 'nenhuma'}")
    elif ordem.get("versao") and not do_pacote:
        avisos.append(f"nem a ficha nem a pasta informam versão; a ordem pede {ordem['versao']}")
    if re.search(r"FAIL|HOLD|REPROV|BLOCK|BLOQ", str(auditoria.get("status_final")), re.I):
        motivos.append(f"auditoria da pasta: {auditoria['status_final']}")
    if ficha["modo"] not in (None, "CALENDARIO_RASCUNHO_OK") or ficha["app"]:
        # Na revisão o rascunho já existe no Studio Web: a ficha antiga não impede conferir.
        (avisos if ordem["tipo"] == REVISAO else motivos).append(
            f"modo de entrega não é rascunho Web: {ficha['modo'] or 'App Mobile'}")
    elif ficha["modo"] is None and not ficha["grade_web"]:
        motivos.append("a ficha não diz que o item é da Grade Regular do Studio Web")
    gates = auditoria.get("gates") if isinstance(auditoria.get("gates"), dict) else {}
    reprovados = [n for n, g in gates.items() if (g.get("status") if isinstance(g, dict) else g) == "FAIL"]
    if reprovados:
        avisos.append(f"a auditoria da pasta tem reprovação em {', '.join(reprovados)}")
    motivos += conferir_bloqueios(sku, ficha["produto"], ordem, regras)
    aprovada = ordem.get("legenda_aprovada")
    escrito = so_letras(montar_descricao(aprovada["texto"], aprovada["hashtags"]) if aprovada
                        else montar_descricao(ficha["legenda"], ficha["hashtags"]))
    pausados = [p for p in config["contas"][ordem["conta"]].get("pausados", []) if so_letras(p) in escrito]
    if pausados and (ordem["tipo"] == INCLUSAO or "descricao" in ordem["correcoes"]):
        motivos.append(f"o texto contém o termo de um rascunho pausado {pausados}: o robô não poderia reabrir o próprio "
                       "rascunho. Deixe o termo mais específico em 'pausados', no config.json")
    avisos += avisos_do_slot(ficha["data_slot"], hora_de_brasilia(ordem["slot"]))
    if motivos:
        raise Recusa("ELEGIBILIDADE_DIVERGENTE", motivos)

    # Texto: a substituição aprovada prevalece sobre a ficha.
    momento, origem_horario = janela(ordem, agora, regras.get("antecedencia_minutos", 20))
    legenda, hashtags = ficha["legenda"], ficha["hashtags"]
    if ordem.get("legenda_aprovada"):
        legenda, hashtags = ordem["legenda_aprovada"]["texto"], ordem["legenda_aprovada"]["hashtags"]
        legenda = legenda.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not identifica(legenda, ficha["produto"]):  # o titular aprovou este texto: avisa, não barra
            avisos.append("a legenda aprovada não cita o nome do produto")
    problemas = higiene(legenda, hashtags, ficha["produto"], regras, (momento or agora).date(),
                        exigir_produto=not ordem.get("legenda_aprovada"))
    if problemas and ordem["tipo"] == REVISAO and "descricao" not in ordem["correcoes"]:
        avisos += [f"texto de referência: {p}" for p in problemas]  # nada será escrito: só avisa
    elif problemas:
        raise Recusa("ERRO", [f"texto: {p}" for p in problemas])

    # Arquivos: lidos, nunca alterados.
    duracao, medidas = duracao_mp4(pasta / VIDEO), medidas_png(pasta / CAPA)
    hashes = {"mp4_sha256": sha256(pasta / VIDEO), "capa_sha256": sha256(pasta / CAPA)}
    trocados = []
    for nome, da_auditoria in (("mp4_sha256", "mp4_sha256"), ("capa_sha256", "cover_sha256")):
        # O código aprovado na ordem decide; sem ele, vale o da auditoria da pasta.
        referencia = ordem.get(nome) or auditoria.get(da_auditoria)
        if not referencia:
            avisos.append(f"sem {nome} de referência")
        elif str(referencia).lower() != hashes[nome]:
            trocados.append(f"arquivo diferente do que foi auditado ou aprovado: {nome}")
        elif auditoria.get(da_auditoria) and str(auditoria[da_auditoria]).lower() != hashes[nome]:
            avisos.append(f"a auditoria da pasta tem um {nome} antigo")
    if trocados:
        raise Recusa("ELEGIBILIDADE_DIVERGENTE", trocados)
    if auditoria.get("status_final"):
        avisos.append(f"auditoria da pasta: {auditoria['status_final']}")
    return {
        "ordem_id": ordem["ordem_id"], "tipo": ordem["tipo"], "conta": ordem["conta"],
        "sku": sku_do_item(sku, ficha["produto"]), "dispensa_48h": ordem.get("dispensa_48h") or None,
        "dispensas": ordem.get("dispensas") or [],
        "versao": versao, "modo": ordem["modo"], "gravar": ordem["gravar"], "produto": ficha["produto"],
        "slot": hora_de_brasilia(ordem["slot"]).isoformat(), "draft_id": ordem.get("draft_id"),
        "trecho_atual": ordem.get("trecho_atual") or None, "correcoes": sorted(ordem.get("correcoes") or []), "pasta": str(pasta),
        "video": str(pasta / VIDEO), "capa": str(pasta / CAPA), "duracao_s": duracao, "capa_px": list(medidas),
        **hashes, "descricao": montar_descricao(legenda, hashtags),
        "descricao_da_ficha": montar_descricao(ficha["legenda"], ficha["hashtags"]),
        "origem_legenda": "substituicao aprovada" if ordem.get("legenda_aprovada") else "ficha",
        "programar_para": momento.isoformat() if momento else None,
        "estados": [] if momento else ["HORARIO_VENCIDO"],
        "motivo_horario": origem_horario, "aprovacao": ordem["elegibilidade"], "avisos": avisos}


# --- travas e checkpoints ---------------------------------------------------
class Diario:
    """Registro em disco do que foi tentado, para nunca repetir um envio às cegas."""

    def __init__(self, pasta):
        self.travas = Path(pasta) / "travas"
        self.itens = Path(pasta) / "checkpoints"

    def _trava(self, conta, tipo):
        return self.travas / f"{conta.lstrip('@')}_{tipo}.json"

    def travar(self, conta, tipo, motivo):
        gravar_json(self._trava(conta, tipo), {"motivo": motivo, "em": datetime.now(BRASILIA).isoformat()})

    def motivo_da_trava(self, conta, tipo):
        caminho = self._trava(conta, tipo)
        return self._ler(caminho)["motivo"] if caminho.exists() else None

    def liberar(self, conta, tipo, motivo):
        """Só por ação do titular. A trava não é apagada: vira histórico."""
        caminho = self._trava(conta, tipo)
        if not caminho.exists():
            return False
        agora = datetime.now(BRASILIA)
        antiga = self._ler(caminho)
        gravar_json(caminho.with_name(f"liberada_{agora:%Y%m%d_%H%M%S}_{caminho.name}"),
                     {**antiga, "liberada_em": agora.isoformat(), "motivo_liberacao": motivo})
        caminho.unlink()
        return True

    @staticmethod
    def _ler(caminho):
        try:
            dados = json.loads(caminho.read_text(encoding="utf-8"))
            if dados["fase"] if caminho.parent.name == "checkpoints" else dados["motivo"]:
                return dados
        except (ValueError, KeyError, TypeError):
            pass
        raise Recusa("RECONCILIACAO_NECESSARIA", f"registro ilegível: {caminho}", parada=True)

    def registros(self):
        return [self._ler(c) for c in sorted(self.itens.glob("*.json"))]

    def concluir(self, ordem_id, existe, motivo):
        """O titular conferiu na tela uma ordem que ficou sem conclusão e diz se o rascunho existe."""
        caminho = self.itens / f"{ordem_id}.json"
        if not caminho.exists() or self._ler(caminho)["fase"] == "FECHAMENTO":
            return False
        self.anotar({"ordem_id": ordem_id}, "FECHAMENTO", conclusao_do_titular=motivo,
                    codigos=["RASCUNHO_SALVO" if existe else NAO_ENVIADO])
        return True

    def conferir(self, plano):
        """Barra trava aberta, tentativa sem fechamento, ordem repetida, vídeo e horário já usados."""
        caminho = self._trava(plano["conta"], plano["tipo"])
        if caminho.exists():
            raise Recusa("TRAVA_ABERTA", self._ler(caminho)["motivo"], parada=True)
        for r in self.registros():
            if r["conta"] == plano["conta"] and r["fase"] != "FECHAMENTO":
                raise Recusa("RECONCILIACAO_NECESSARIA",
                             f"a ordem {r['ordem_id']} ficou sem conclusão ({r['fase']})", parada=True)
        if (self.itens / f"{plano['ordem_id']}.json").exists():
            raise Recusa("RECONCILIACAO_NECESSARIA", f"a ordem {plano['ordem_id']} já foi executada")
        for r in self.registros():
            # Tentativa incerta também conta: só fica de fora o que comprovadamente não foi enviado.
            if not plano["tipo"] == INCLUSAO == r["tipo"] or NAO_ENVIADO in r.get("codigos", []):
                continue
            if r["mp4_sha256"] == plano["mp4_sha256"]:
                raise Recusa("RECONCILIACAO_NECESSARIA",
                             f"este vídeo já foi usado em {r['conta']}, slot {r['slot']} (ordem {r['ordem_id']})")
            if r["conta"] == plano["conta"] and (r["slot"] == plano["slot"] or (
                    plano["programar_para"] and r["programar_para"] == plano["programar_para"])):
                raise Recusa("RECONCILIACAO_NECESSARIA",
                             f"a ordem {r['ordem_id']} já usa este slot ou horário nesta conta")
            if not plano["dispensa_48h"] and (r["conta"], r["sku"]) == (plano["conta"], plano["sku"]) and abs(
                    datetime.fromisoformat(r["programar_para"] or r["slot"])
                    - datetime.fromisoformat(plano["programar_para"] or plano["slot"])) < timedelta(hours=48):
                raise Recusa("ELEGIBILIDADE_DIVERGENTE",
                             f"o SKU {r['sku']} já foi incluído a menos de 48 h nesta conta (ordem {r['ordem_id']})")

    def anotar(self, plano, fase, **dados):
        """Fases: INTENCAO (antes do upload), PRE_SALVAMENTO e FECHAMENTO (depois de reabrir)."""
        caminho = self.itens / f"{plano['ordem_id']}.json"
        antigo = self._ler(caminho) if caminho.exists() else dict(plano)
        agora = datetime.now(BRASILIA).isoformat(timespec="seconds")
        gravar_json(caminho, {**antigo, **dados, "fase": fase,
                               "historico": [*antigo.get("historico", []), {"fase": fase, "em": agora}]})
