#!/usr/bin/env python3
"""ABU — robô de inclusão de rascunhos do TikTok Studio Web.

VERSÃO DE TRANSIÇÃO: por enquanto só inclui a música. A inclusão completa do rascunho
(vídeo, capa, descrição, formulário e verificações) depende do mapeamento das telas que faltam.
Sem IA e sem tokens. Nunca publica, agenda, vincula produto ou autoriza anúncio.

Comandos:
  entrar    abre o navegador do robô para o login manual
  mapear    registra os elementos da tela para calibrar o config.json
  executar  processa um rascunho (--rascunho) ou todos (--todos)
  conferir  confere uma ordem e a pasta do slot, sem abrir o navegador nem gravar nada
  liberar   libera uma trava (--conta --tipo) ou conclui uma ordem interrompida (--ordem-id --existe); só o titular
  versao    mostra o código que identifica exatamente este pacote
  ordem     DESATIVADO até o orquestrador fornecer a autorização e o registro da ordem

Sem --gravar, "executar" apenas simula: faz tudo e cancela no final.
Códigos de saída: 0 = ok, 1 = falha em rascunho, 2 = não pôde começar.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

PASTA = Path(__file__).resolve().parent
A_CALIBRAR = "A_CALIBRAR"
# Última barreira: o robô se recusa a clicar em qualquer elemento com estes textos.
PROIBIDO = re.compile(r"publicar|programar|agendar|\bpost\b|schedule|excluir|apagar|delete"
                      r"|vincular|adicionar\s+(produto|link)|autoriza|descartar|discard|substituir|replace", re.I)
# O botão final muda de nome (Publicar/Programar/Agendar); por isso também é barrado pelo código da tela.
BOTAO_FINAL = '[data-e2e="post_video_button"]'
SINAIS_DE_BLOQUEIO = re.compile(r"captcha|verifique para continuar|verify to continue"
                                r"|arraste o controle|drag the slider", re.I)


class Parar(Exception):
    """Condição que impede a execução inteira."""


class FalhaNoItem(Exception):
    """Falha em um rascunho; o lote para nele."""


def ler_json(caminho, padrao=None):
    caminho = Path(caminho)
    if not caminho.exists():
        return padrao
    return json.loads(caminho.read_text(encoding="utf-8"))


def gravar_json(caminho, dados):
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temporario = caminho.with_suffix(".tmp")
    temporario.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporario, caminho)


class Trava:
    """Impede duas execuções simultâneas. O sistema a libera mesmo se o processo morrer."""

    def __init__(self, caminho):
        self.caminho = Path(caminho)

    def __enter__(self):
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self.arquivo = open(self.caminho, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.arquivo.seek(0)
                msvcrt.locking(self.arquivo.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.arquivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.arquivo.close()
            raise Parar("Já existe uma execução do robô em andamento")
        return self

    def __exit__(self, *_):
        self.arquivo.close()


def limpar_antigos(pasta, dias=7):
    limite = time.time() - dias * 86400
    for arquivo in Path(pasta).glob("*.png"):
        if arquivo.stat().st_mtime < limite:
            arquivo.unlink()


class Robo:
    def __init__(self, config, conta, pagina, pasta_dados):
        self.cfg = config
        self.conta = conta
        self.dados_conta = config["contas"][conta]
        self.sel = config["seletores"]
        self.pagina = pagina
        self.pasta = Path(pasta_dados)
        self.espera = config.get("espera_ms", 20000)
        self.conta_conferida = False
        pagina.set_default_timeout(self.espera)

    # --- utilidades -------------------------------------------------------
    def clicar(self, elemento):
        texto = " ".join(filter(None, [
            elemento.inner_text(), elemento.get_attribute("aria-label"), elemento.get_attribute("title")]))
        if PROIBIDO.search(texto):
            raise Parar(f"Clique proibido bloqueado: {texto.strip()[:80]!r}")
        if elemento.evaluate("(e, s) => !!e.closest(s) || !!e.querySelector(s)", BOTAO_FINAL):
            raise Parar("Clique proibido bloqueado: botão final de publicação")
        elemento.click()

    def unico(self, nome, dentro=None):
        achados = (dentro or self.pagina).locator(self.sel[nome])
        achados.first.wait_for(state="visible")
        total = achados.count()
        if total != 1:
            raise FalhaNoItem(f"Esperava 1 elemento para '{nome}', encontrei {total}")
        return achados

    def conferir_bloqueio(self):
        if "/login" in self.pagina.url:
            raise Parar("Sessão sem login. Rode o comando 'entrar'.")
        if SINAIS_DE_BLOQUEIO.search(self.pagina.locator("body").inner_text()):
            raise Parar("O TikTok pediu verificação. Resolva manualmente; o robô não tenta contornar.")

    def foto(self, nome):
        limpo = re.sub(r"\W+", "_", nome)[:40]
        destino = self.pasta / "evidencias" / f"{datetime.now():%Y%m%d_%H%M%S}_{limpo}.png"
        destino.parent.mkdir(parents=True, exist_ok=True)
        self.pagina.screenshot(path=str(destino))
        return str(destino)

    # --- conta ------------------------------------------------------------
    def abrir_menu_da_conta(self):
        """Clica na foto do perfil (canto superior direito) até o menu aparecer."""
        perfil = self.pagina.locator(self.sel["conta_logada"])
        for seletor in self.sel["botao_avatar"]:
            candidatos = self.pagina.locator(seletor)
            for i in reversed(range(min(candidatos.count(), 6))):
                area = candidatos.nth(i).bounding_box()
                largura = self.pagina.evaluate("innerWidth")
                if not area or area["y"] > 120 or area["x"] < largura / 2:
                    continue
                self.clicar(candidatos.nth(i))
                try:
                    perfil.first.wait_for(state="visible", timeout=self.cfg.get("espera_menu_ms", 3000))
                    return True
                except Exception:
                    self.pagina.keyboard.press("Escape")
        return False

    def conferir_conta(self, menu_aberto=False):
        if not menu_aberto and not self.abrir_menu_da_conta():
            raise Parar("Não consegui abrir o menu do perfil para confirmar a conta")
        perfil = self.pagina.locator(self.sel["conta_logada"])
        achadas = {(perfil.nth(i).get_attribute("href") or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1]
                   for i in range(perfil.count())}
        if achadas != {self.conta}:
            raise Parar(f"Conta errada: esperava {self.conta}, a tela mostra {sorted(achadas)}")
        self.pagina.keyboard.press("Escape")

    # --- lista de rascunhos -----------------------------------------------
    def abrir_lista(self):
        self.pagina.goto(self.cfg["url_rascunhos"], wait_until="domcontentloaded")
        linhas = self.pagina.locator(self.sel["linha_rascunho"])
        try:
            linhas.first.wait_for(state="visible")
        except Exception:
            self.conferir_bloqueio()
            raise Parar("A lista de rascunhos não apareceu. A tela pode ter mudado.")
        self.conferir_bloqueio()
        if not self.conta_conferida:
            self.conferir_conta()
            self.conta_conferida = True
        anterior = -1
        while linhas.count() != anterior:  # a lista pode carregar ao rolar
            anterior = linhas.count()
            linhas.last.scroll_into_view_if_needed()
            self.pagina.wait_for_timeout(self.cfg.get("espera_rolagem_ms", 1500))
        return linhas

    def titulos(self):
        linhas = self.abrir_lista()
        return [linhas.nth(i).locator(self.sel["titulo_rascunho"]).first.inner_text().strip()
                for i in range(linhas.count())]

    def abrir_editor(self, titulo):
        linhas = self.abrir_lista()
        iguais = [i for i in range(linhas.count())
                  if linhas.nth(i).locator(self.sel["titulo_rascunho"]).first.inner_text().strip() == titulo]
        if len(iguais) != 1:
            raise FalhaNoItem(f"Encontrei {len(iguais)} rascunhos com este título; preciso de exatamente 1")
        self.clicar(self.unico("abrir_rascunho", linhas.nth(iguais[0])))
        self.unico("botao_sons")
        endereco = re.search(r"(?<!\d)\d{11,13}(?!\d)", self.pagina.url)
        self.clicar(self.unico("botao_sons"))
        self.unico("clipe_video")  # a linha do tempo carregou
        self.pagina.wait_for_timeout(self.cfg.get("espera_editor_ms", 3000))
        return endereco.group() if endereco else None

    def reabrir(self, titulo, rascunho_id):
        novo = self.abrir_editor(titulo)
        if novo != rascunho_id:
            raise FalhaNoItem(f"O ID do rascunho mudou de {rascunho_id} para {novo}")

    # --- editor -----------------------------------------------------------
    def volume(self, elemento):
        self.clicar(elemento)
        texto = self.unico("campo_db").input_value().replace("−", "-").replace(",", ".")
        numero = re.search(r"-?\d+(\.\d+)?", texto)
        if not numero:
            raise FalhaNoItem(f"Não consegui ler o volume: {texto!r}")
        return float(numero.group())

    def conferir_audio(self):
        musica = self.volume(self.unico("barra_musica"))
        original = self.volume(self.unico("clipe_video"))
        return musica, original

    def exigir_volumes(self, momento):
        esperado = (float(self.cfg["volume_musica_db"]), float(self.cfg["volume_original_db"]))
        lido = self.conferir_audio()
        if lido != esperado:
            raise FalhaNoItem(f"Volumes {momento}: música {lido[0]:g} dB, original {lido[1]:g} dB")

    def filtrar_uso_comercial(self):
        self.clicar(self.unico("filtro_abrir"))
        grupo = self.unico("filtro_grupo")
        if "uso comercial" not in grupo.inner_text().lower():
            raise FalhaNoItem("O filtro Uso comercial não está onde deveria")
        ativo = self.pagina.locator(self.sel["filtro_ativo"])
        if not ativo.count():
            self.clicar(self.unico("filtro_opcao"))
            ativo.first.wait_for(state="visible")
        self.clicar(self.unico("filtro_abrir"))  # fecha o painel
        grupo.wait_for(state="hidden")

    def adicionar_faixa(self):
        self.clicar(self.unico("aba_recente"))
        self.filtrar_uso_comercial()
        self.pagina.wait_for_timeout(self.cfg.get("espera_editor_ms", 3000))
        for faixa in self.cfg["faixas"]:
            linha = self.pagina.locator(self.sel["linha_faixa"].replace("{id}", faixa["id"])).filter(
                has=self.pagina.get_by_text(faixa["nome"], exact=True))
            if linha.count() == 1:
                linha.hover()
                self.clicar(self.unico("botao_mais", linha))
                self.unico("barra_musica")
                self.pagina.wait_for_timeout(self.cfg.get("espera_editor_ms", 3000))
                return faixa["nome"]
        raise FalhaNoItem(f"Nenhuma faixa autorizada em Recente: {[f['nome'] for f in self.cfg['faixas']]}")

    def conferir_duracao(self):
        """A música não pode passar do fim do vídeo, senão aumentaria a duração da publicação."""
        video = self.unico("clipe_video").bounding_box()
        musica = self.unico("barra_musica").bounding_box()
        sobra = (musica["x"] + musica["width"]) - (video["x"] + video["width"])
        if sobra > 5:
            raise FalhaNoItem("A música ficou mais longa que o vídeo")
        return sobra > -5

    def salvar(self):
        self.clicar(self.unico("botao_salvar_editor"))
        pronto = self.pagina.locator(self.sel["botao_salvar_rascunho"])
        pronto.wait_for(state="visible", timeout=self.cfg.get("espera_processamento_ms", 120000))
        self.clicar(pronto)
        try:
            self.pagina.locator(self.sel["linha_rascunho"]).first.wait_for(
                state="visible", timeout=self.cfg.get("espera_salvar_ms", 60000))
        except Exception:
            pass  # quem decide se salvou é a reabertura do rascunho

    def processar(self, titulo, gravar):
        rascunho_id = self.abrir_editor(titulo)
        base = {"id": rascunho_id}
        if self.pagina.locator(self.sel["barra_musica"]).count():
            musica, original = self.conferir_audio()
            certo = (musica, original) == (self.cfg["volume_musica_db"], self.cfg["volume_original_db"])
            return {**base, "status": "JA_TEM_MUSICA" if certo else "JA_TEM_MUSICA_VOLUME_DIFERENTE",
                    "musica_db": musica, "original_db": original}
        base["faixa"] = self.adicionar_faixa()
        self.clicar(self.unico("barra_musica"))
        campo = self.unico("campo_db")
        campo.click()
        campo.press("Control+A")
        campo.press_sequentially(f"{self.cfg['volume_musica_db']:g}")
        campo.press("Enter")
        self.exigir_volumes("antes de salvar")
        base["musica_cobre_o_video"] = self.conferir_duracao()
        if not gravar:
            base["evidencia"] = self.foto("simulado_" + titulo)
            self.clicar(self.unico("botao_cancelar"))
            # Prova de que a simulação não deixou nada: reabre e confere.
            self.reabrir(titulo, rascunho_id)
            if self.pagina.locator(self.sel["barra_musica"]).count():
                raise FalhaNoItem("A simulação alterou o rascunho: a música ficou salva")
            return {**base, "status": "SIMULADO_OK"}
        self.salvar()
        # Prova: reabre o rascunho e confere o que ficou salvo.
        self.reabrir(titulo, rascunho_id)
        if not self.pagina.locator(self.sel["barra_musica"]).count():
            raise FalhaNoItem("A música não ficou salva no rascunho")
        self.exigir_volumes("após reabrir")
        return {**base, "status": "MUSICA_VALIDADA", "evidencia": self.foto(titulo)}


def pausado(titulo, dados_conta):
    return any(p.lower() in titulo.lower() for p in dados_conta.get("pausados", []))


def escolher(titulos, trecho, dados_conta):
    achados = [t for t in titulos if trecho.lower() in t.lower()]
    if len(achados) != 1:
        raise Parar(f"O trecho {trecho!r} corresponde a {len(achados)} rascunhos; use um texto mais específico")
    if pausado(achados[0], dados_conta):
        raise Parar(f"Rascunho pausado, não será alterado: {achados[0][:60]!r}")
    return achados


def executar(config, conta, pagina, pasta_dados, rascunho=None, todos=False, gravar=False, limite=None):
    """Processa os rascunhos e devolve o relatório."""
    faltando = [k for k, v in config["seletores"].items() if v == A_CALIBRAR]
    if faltando:
        raise Parar(f"Robô ainda não calibrado. Rode 'mapear'. Faltam: {', '.join(faltando)}")
    pasta = Path(pasta_dados)
    arquivo_prova = pasta / "homologacao.json"
    provas = ler_json(arquivo_prova, {})
    arquivo_concluidos = pasta / "concluidos.json"  # para o próximo lote seguir de onde este parou
    concluidos = ler_json(arquivo_concluidos, {})
    if todos and gravar and conta not in provas:
        raise Parar("Antes do lote, valide um único rascunho desta conta com --rascunho e --gravar")
    limpar_antigos(pasta / "evidencias")

    robo = Robo(config, conta, pagina, pasta)
    comeco = time.monotonic()
    antes = robo.titulos()
    if todos:
        # Se um pausado não for reconhecido pela legenda, ele poderia ser alterado: melhor parar.
        sumidos = [p for p in robo.dados_conta.get("pausados", []) if not any(p.lower() in t.lower() for t in antes)]
        if sumidos:
            raise Parar(f"Não reconheci na lista os rascunhos pausados {sumidos}. Ajuste 'pausados' no config.json")
        prontos = concluidos.get(conta, [])
        fila = [t for t in antes if not pausado(t, robo.dados_conta) and t not in prontos][:limite]
    else:
        fila = escolher(antes, rascunho, robo.dados_conta)

    relatorio = {"inicio": datetime.now().isoformat(timespec="seconds"), "executor": config.get("executor", "abu"),
                 "conta": conta, "modo": "GRAVAR" if gravar else "SIMULAR", "rascunhos_antes": len(antes),
                 "pausados_preservados": [t for t in antes if pausado(t, robo.dados_conta)],
                 "itens": [], "sucesso": True}
    destino = pasta / "relatorios" / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{conta.lstrip('@')}.json"
    try:
        for n, titulo in enumerate(fila):
            if n and time.monotonic() - comeco > config.get("tempo_maximo_lote_s", 540):
                relatorio["nao_processados"] = fila[n:]
                relatorio["observacao"] = "Tempo do lote esgotado; rode de novo para continuar"
                break
            if n:
                pagina.wait_for_timeout(config.get("pausa_entre_itens_ms", 5000))
            try:
                resultado = robo.processar(titulo, gravar)
            except Exception as erro:
                relatorio["sucesso"] = False
                relatorio["itens"].append({"titulo": titulo, "status": "ERRO", "motivo": str(erro).split("\n")[0],
                                           "evidencia": robo.foto("erro_" + titulo)})
                relatorio["nao_processados"] = fila[n + 1:]
                break
            relatorio["itens"].append({"titulo": titulo, **resultado})
            print(f"{resultado['status']}: {titulo[:70]}")
            if resultado["status"] in ("MUSICA_VALIDADA", "JA_TEM_MUSICA"):
                concluidos[conta] = sorted({*concluidos.get(conta, []), titulo})
                gravar_json(arquivo_concluidos, concluidos)
            if resultado["status"] == "MUSICA_VALIDADA" and conta not in provas:
                provas[conta] = {"titulo": titulo, "em": datetime.now().isoformat(timespec="seconds")}
                gravar_json(arquivo_prova, provas)
        relatorio["rascunhos_depois"] = len(robo.titulos())
        if relatorio["rascunhos_depois"] != len(antes):
            relatorio["sucesso"] = False
            relatorio["alerta"] = "A quantidade de rascunhos mudou durante a execução"
    except Exception as erro:
        relatorio["sucesso"] = False
        relatorio["alerta"] = str(erro).split("\n")[0]
    finally:
        relatorio["fim"] = datetime.now().isoformat(timespec="seconds")
        gravar_json(destino, relatorio)
    relatorio["arquivo"] = str(destino)
    return relatorio


# Coleta só a estrutura dos elementos visíveis: sem cookies, senhas ou parâmetros de endereço.
COLETOR = """() => {
  const atributos = ['id','role','type','aria-label','title','placeholder','data-e2e','data-tt','data-testid'];
  return [...document.querySelectorAll('*')].filter(e => {
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height || e.type === 'password') return false;
    return e.matches('button,a,input,[role],[aria-label],[data-e2e],[data-tt],[data-testid]')
      || (e.children.length === 0 && e.textContent.trim());
  }).slice(0, 4000).map(e => {
    const r = e.getBoundingClientRect(), a = {};
    for (const n of atributos) if (e.getAttribute(n)) a[n] = e.getAttribute(n).slice(0, 80);
    const pais = []; let p = e.parentElement;
    for (let i = 0; p && i < 4; i++, p = p.parentElement)
      pais.push(p.tagName.toLowerCase() + '.' + String(p.getAttribute('class') || '').slice(0, 100));
    return {tag: e.tagName.toLowerCase(), classe: String(e.getAttribute('class') || '').slice(0, 160),
      texto: (e.innerText || '').trim().slice(0, 80), valor: e.tagName === 'INPUT' ? String(e.value).slice(0, 20) : undefined,
      atributos: a, pais, area: [r.x, r.y, r.width, r.height].map(Math.round)};
  });
}"""

ETAPAS_DO_MAPA = [
    ("1_lista", "Deixe aberta a lista de Rascunhos"),
    ("2_detalhes", "Abra UM rascunho sem música (tela Detalhes)"),
    ("3_sons_recente", "Clique em Sons e depois em Recente"),
    ("4_musica_no_video", "Clique no + da faixa e depois na barra da música, até aparecer o volume em dB"),
    ("5_video_selecionado", "Clique no vídeo na linha do tempo, até aparecer o volume dele em dB"),
]


def mapear(pagina, pasta_dados, conta, aguardar=input):
    pasta = Path(pasta_dados) / "mapa" / conta.lstrip("@")
    pasta.mkdir(parents=True, exist_ok=True)
    for nome, instrucao in ETAPAS_DO_MAPA:
        aguardar(f"\n{instrucao}.\nQuando estiver pronto, volte aqui e aperte Enter: ")
        quadros = []
        for quadro in pagina.frames:
            try:
                quadros.append({"endereco": quadro.url.split("?")[0], "elementos": quadro.evaluate(COLETOR)})
            except Exception as erro:
                quadros.append({"endereco": quadro.url.split("?")[0], "erro": str(erro).split("\n")[0]})
        gravar_json(pasta / f"{nome}.json", quadros)
        pagina.screenshot(path=str(pasta / f"{nome}.png"))
    print(f"\nPronto. No TikTok, clique em CANCELAR para não salvar o teste.\nArquivos em: {pasta}")


def abrir_navegador(pw, config, conta, pasta_dados):
    dados = config["contas"][conta]
    perfil = Path(pasta_dados) / "perfis" / conta.lstrip("@")
    perfil.mkdir(parents=True, exist_ok=True)
    return pw.chromium.launch_persistent_context(
        str(perfil), channel=dados["navegador"], headless=False, no_viewport=True,
        locale="pt-BR", args=["--start-maximized"])


def entrar(pagina, config, conta, pasta_dados, aguardar=input):
    """Login manual; ao final confirma a conta, para descobrir problemas com você presente."""
    aguardar(f"Entre na conta {conta} na janela aberta. Quando vir a lista de rascunhos, aperte Enter aqui: ")
    robo = Robo(config, conta, pagina, pasta_dados)
    pagina.goto(config["url_rascunhos"], wait_until="domcontentloaded")
    pagina.wait_for_timeout(config.get("espera_editor_ms", 3000))
    robo.conferir_bloqueio()
    if robo.abrir_menu_da_conta():
        robo.conferir_conta(menu_aberto=True)
    else:
        aguardar("Clique na foto do perfil, no alto à direita, deixe o menu aberto e aperte Enter aqui: ")
        gravar_json(Path(pasta_dados) / "mapa" / conta.lstrip("@") / "menu.json", pagina.evaluate(COLETOR))
        robo.conferir_conta(menu_aberto=True)
        raise Parar("A conta está certa, mas falta calibrar o botão do perfil. "
                    "Envie o arquivo menu.json da pasta 'mapa'")
    print(f"Conta confirmada: {conta}")


def pacote_sha256(pasta=PASTA, config=None):
    """Identifica programa e configuração juntos: mudou um byte de qualquer um, muda o código."""
    resumo = hashlib.sha256()
    programas = {a.relative_to(pasta).as_posix(): a for a in Path(pasta).rglob("*.py")}  # subpasta também é carregada
    for nome, arquivo in [*sorted(programas.items()), ("config", Path(config or Path(pasta) / "config.json"))]:
        resumo.update(f"{nome}\0{hashlib.sha256(arquivo.read_bytes()).hexdigest()}\n".encode())
    return resumo.hexdigest()


def conferir(config, pasta_dados, arquivo, sha=None):
    """Ensaio sem tela: diz se o item seguiria e mostra o que seria escrito."""
    import preparo
    try:
        ordem = preparo.ler_ordem(arquivo, sha)
        plano = preparo.preparar(ordem, config)
        preparo.Diario(pasta_dados).conferir(plano)
        plano["disco_livre_gib"] = preparo.conferir_disco(
            Path(pasta_dados).anchor or "/", config["regras"].get("disco_minimo_gib", 10))
        return {"situacao": "PRONTO", **plano}
    except preparo.Recusa as recusa:
        return {"situacao": recusa.codigo, "motivos": recusa.motivos, "parada_geral": recusa.parada}
    except Exception as erro:  # a fila precisa sempre de uma resposta legível
        return {"situacao": "ERRO", "motivos": [f"{type(erro).__name__}: {erro}"], "parada_geral": False}


def criar_ordem(config, conta, argumentos, agora=None):
    """Monta a ordem de classe B para a fila local. Só existe com autorização expressa."""
    regra = config["ordem"]
    agora = agora or datetime.now(timezone.utc)
    marca = f"{agora:%Y%m%dT%H%M%SZ}"
    ordem_id = f"ABU-{conta.lstrip('@').replace('.', '-')}-{marca}"
    programa = PASTA / "abu.py"
    objetivo = f"Incluir música comercial em rascunhos de {conta}, sem publicar nem programar"
    resumo = lambda texto: hashlib.sha256(texto.encode()).hexdigest()
    registro = {
        "task_id": ordem_id, "objective_hash": resumo(objetivo), "owner_front": regra["frente"],
        "risk_class": "B", "orchestrator_of_record": regra["orquestrador"], "executor_of_record": "abu",
        "execution_surface": "TikTok Studio Web (rascunhos)", "checkpoint_ref": ordem_id,
        "target_component": f"rascunhos:{conta}", "input_state_hash": resumo(marca + " ".join(argumentos)),
        "duplicate_check": {"status": "CLEAR"}, "role_boundary_check": {"status": "PASS"},
        "rollback_plan": "Remover a faixa manualmente no editor do rascunho; nada é publicado"}
    dados = {"script_path": str(programa), "expected_sha256": hashlib.sha256(programa.read_bytes()).hexdigest(),
             "args": argumentos, "timeout": 840, "execution_dispatch_record": registro}
    canonico = json.dumps(dados, sort_keys=True, separators=(",", ":"))
    return {
        "order_id": ordem_id, "policy_id": regra["politica"], "owner_front": regra["frente"], "objective": objetivo,
        "capability_id": "APPROVED_PYTHON", "risk_class": "B", "created_at": agora.isoformat(),
        "expires_at": (agora + timedelta(minutes=30)).isoformat(), "supervisor_authorized": True,
        "input_refs": [], "payload": dados, "acceptance_criteria": "Código de saída 0 e relatório com sucesso",
        "rollback": registro["rollback_plan"], "timeout_seconds": 860, "hash": resumo(canonico)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("comando", choices=["entrar", "mapear", "executar", "conferir", "liberar", "versao", "ordem"])
    p.add_argument("--conta")
    p.add_argument("--arquivo", help="arquivo JSON da ordem do item (conferir)")
    p.add_argument("--arquivo-sha256", help="código da ordem autorizada; recusa se o arquivo mudou")
    p.add_argument("--pacote-sha256", help="código do pacote aprovado; recusa se o programa ou a configuração mudou")
    p.add_argument("--tipo", choices=["INCLUSAO", "REVISAO"], help="fluxo da trava (liberar)")
    p.add_argument("--ordem-id", help="ordem que ficou sem conclusão (liberar)")
    p.add_argument("--existe", choices=["sim", "nao"], help="o rascunho dessa ordem existe no TikTok? (liberar)")
    p.add_argument("--motivo", help="o que foi conferido antes de liberar")
    p.add_argument("--rascunho", help="trecho do texto de um único rascunho")
    p.add_argument("--todos", action="store_true")
    p.add_argument("--gravar", action="store_true", help="salva de verdade; sem isto, apenas simula")
    p.add_argument("--limite", type=int, help="máximo de rascunhos no lote")
    p.add_argument("--autorizado", action="store_true", help="confirma que o responsável autorizou esta ordem")
    p.add_argument("--config", default=str(PASTA / "config.json"))
    a = p.parse_args(argv)
    if not sys.stdout.isatty():  # emojis nos títulos não podem derrubar a execução pela fila
        sys.stdout.reconfigure(encoding="ascii", errors="backslashreplace")
        sys.stderr.reconfigure(encoding="ascii", errors="backslashreplace")
    if a.comando in ("executar", "ordem") and bool(a.rascunho) == a.todos:
        p.error("use --rascunho OU --todos")
    if a.limite is not None and a.limite < 1:
        p.error("--limite precisa ser 1 ou mais")

    try:
        try:
            config = ler_json(a.config)
        except ValueError:
            raise Parar(f"Configuração ilegível: {a.config}")
        if not config:
            raise Parar(f"Configuração não encontrada: {a.config}")
        if a.pacote_sha256 is not None and pacote_sha256(config=a.config) != a.pacote_sha256.lower():
            raise Parar("O programa ou a configuração mudou depois da aprovação")
        if a.comando == "versao":
            print(pacote_sha256(config=a.config))
            return 0
        pasta_dados = Path(os.path.expandvars(config["pasta_dados"]))
        if not pasta_dados.is_absolute():  # sem isto, travas e registros seriam procurados no lugar errado
            raise Parar(f"Pasta de dados inválida: {pasta_dados}")
        if a.comando == "conferir":
            if not a.arquivo or not Path(a.arquivo).is_file():
                raise Parar(f"Arquivo da ordem não encontrado: {a.arquivo}")
            resultado = conferir(config, pasta_dados, a.arquivo, a.arquivo_sha256)
            print(json.dumps(resultado, ensure_ascii=not sys.stdout.isatty(), indent=2))
            return 0 if resultado["situacao"] == "PRONTO" else 2 if resultado["parada_geral"] else 1
        if a.comando == "liberar":
            import preparo
            diario = preparo.Diario(pasta_dados)
            if not a.motivo or not ((a.ordem_id and a.existe) or (a.conta in config["contas"] and a.tipo)):
                raise Parar("Informe --motivo e: --conta e --tipo (trava) ou --ordem-id e --existe (ordem interrompida)")
            feito = (diario.concluir(a.ordem_id, a.existe == "sim", a.motivo) if a.ordem_id
                     else diario.liberar(a.conta, a.tipo, a.motivo))
            if not feito:
                raise Parar("Não encontrei trava ou ordem interrompida com esses dados")
            print("Liberado")
            return 0
        if a.conta not in config["contas"]:
            raise Parar(f"Conta desconhecida. Opções: {', '.join(config['contas'])}")
        if a.comando == "ordem":
            # Desativado: a ordem não pode atestar sozinha autorização e verificações.
            # A autorização, o registro e o hash aprovado do programa virão do orquestrador.
            if not config.get("ordem", {}).get("habilitada"):
                raise Parar("Comando 'ordem' desativado até o orquestrador fornecer autorização e registro")
            if not a.autorizado:
                raise Parar("A ordem só é criada com --autorizado")
            if a.todos and not 1 <= (a.limite or 0) <= 5:
                raise Parar("Pela fila, use --todos com --limite de 1 a 5")
            argumentos = ["executar", "--conta", a.conta]
            argumentos += ["--rascunho", a.rascunho] if a.rascunho else ["--todos", "--limite", str(a.limite)]
            argumentos += ["--gravar"] if a.gravar else []
            ordem = criar_ordem(config, a.conta, argumentos)
            entrada = Path(os.path.expandvars(config["ordem"]["fila"])) / "inbox"
            if not entrada.is_dir():
                raise Parar(f"Fila não encontrada: {entrada}")
            gravar_json(entrada / f"{ordem['order_id']}.json", ordem)
            print(f"Ordem criada: {ordem['order_id']}")
            return 0
        from playwright.sync_api import sync_playwright
        with Trava(pasta_dados / "robo.lock"), sync_playwright() as pw:
            contexto = abrir_navegador(pw, config, a.conta, pasta_dados)
            try:
                pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
                if a.comando in ("entrar", "mapear"):
                    pagina.goto(config["url_rascunhos"], wait_until="domcontentloaded")
                if a.comando == "entrar":
                    entrar(pagina, config, a.conta, pasta_dados)
                    return 0
                if a.comando == "mapear":
                    mapear(pagina, pasta_dados, a.conta)
                    return 0
                relatorio = executar(config, a.conta, pagina, pasta_dados, a.rascunho, a.todos, a.gravar, a.limite)
            finally:
                contexto.close()
        print(json.dumps(relatorio, ensure_ascii=not sys.stdout.isatty(), indent=2))
        return 0 if relatorio["sucesso"] else 1
    except Parar as erro:
        print(f"PARADO: {erro}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
