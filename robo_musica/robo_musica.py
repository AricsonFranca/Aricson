#!/usr/bin/env python3
"""Robô de música do TikTok Studio Web.

Adiciona a faixa comercial em rascunhos, a -40 dB, sem IA e sem tokens.
Nunca publica, agenda, vincula produto ou autoriza anúncio.

Comandos:
  entrar    abre o navegador do robô para o login manual
  mapear    registra os elementos da tela para calibrar o config.json
  executar  processa um rascunho (--rascunho) ou todos (--todos)

Sem --gravar, "executar" apenas simula: faz tudo e cancela no final.
Códigos de saída: 0 = ok, 1 = falha em rascunho, 2 = não pôde começar.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent
A_CALIBRAR = "A_CALIBRAR"
# Última barreira: o robô se recusa a clicar em qualquer elemento com estes textos.
PROIBIDO = re.compile(r"publicar|programar|agendar|\bpost\b|schedule|excluir|apagar|delete"
                      r"|vincular|adicionar produto|autoriza", re.I)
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
    """Impede duas execuções simultâneas."""

    def __init__(self, caminho):
        self.caminho = Path(caminho)

    def __enter__(self):
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.caminho, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise Parar(f"Já existe uma execução em andamento. Se não houver, apague {self.caminho}")
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *_):
        self.caminho.unlink(missing_ok=True)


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
        pagina.set_default_timeout(self.espera)

    # --- utilidades -------------------------------------------------------
    def clicar(self, elemento):
        texto = " ".join(filter(None, [
            elemento.inner_text(), elemento.get_attribute("aria-label"), elemento.get_attribute("title")]))
        if PROIBIDO.search(texto):
            raise Parar(f"Clique proibido bloqueado: {texto.strip()[:80]!r}")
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
        conta_na_tela = self.pagina.locator(self.sel["conta_logada"]).first.inner_text()
        if self.conta.lstrip("@") not in re.split(r"[^\w.]+", conta_na_tela):
            raise Parar(f"Conta errada: esperava {self.conta}, a tela mostra {conta_na_tela!r}")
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
        self.clicar(self.unico("botao_sons"))
        self.unico("clipe_video")  # a linha do tempo carregou
        self.pagina.wait_for_timeout(self.cfg.get("espera_editor_ms", 3000))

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

    def adicionar_faixa(self):
        self.clicar(self.unico("aba_recente"))
        self.pagina.wait_for_timeout(self.cfg.get("espera_editor_ms", 3000))
        for faixa in self.cfg["faixas"]:
            linha = self.pagina.locator(self.sel["linha_faixa"]).filter(
                has=self.pagina.get_by_text(faixa, exact=True))
            if linha.count():
                linha.first.hover()  # o "+" pode só aparecer com o mouse em cima
                self.clicar(self.unico("botao_mais", linha.first))
                self.unico("barra_musica")
                return faixa
        raise FalhaNoItem(f"Nenhuma faixa autorizada em Recente: {self.cfg['faixas']}")

    def processar(self, titulo, gravar):
        self.abrir_editor(titulo)
        if self.pagina.locator(self.sel["barra_musica"]).count():
            musica, original = self.conferir_audio()
            certo = (musica, original) == (self.cfg["volume_musica_db"], self.cfg["volume_original_db"])
            return {"status": "JA_TEM_MUSICA" if certo else "JA_TEM_MUSICA_VOLUME_DIFERENTE",
                    "musica_db": musica, "original_db": original}
        faixa = self.adicionar_faixa()
        self.clicar(self.unico("barra_musica"))
        campo = self.unico("campo_db")
        campo.fill(f"{self.cfg['volume_musica_db']:g}")
        campo.press("Enter")
        self.exigir_volumes("antes de salvar")
        if not gravar:
            self.clicar(self.unico("botao_cancelar"))
            return {"status": "SIMULADO_OK", "faixa": faixa}
        self.clicar(self.unico("botao_salvar_editor"))
        self.clicar(self.unico("botao_salvar_rascunho"))
        self.pagina.wait_for_timeout(self.cfg.get("espera_salvar_ms", 6000))
        # Prova: reabre o rascunho e confere o que ficou salvo.
        self.abrir_editor(titulo)
        if not self.pagina.locator(self.sel["barra_musica"]).count():
            raise FalhaNoItem("A música não ficou salva no rascunho")
        self.exigir_volumes("após reabrir")
        return {"status": "MUSICA_VALIDADA", "faixa": faixa, "evidencia": self.foto(titulo)}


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
    if todos and gravar and conta not in provas:
        raise Parar("Antes do lote, valide um único rascunho desta conta com --rascunho e --gravar")
    limpar_antigos(pasta / "evidencias")

    robo = Robo(config, conta, pagina, pasta)
    antes = robo.titulos()
    if todos:
        fila = [t for t in antes if not pausado(t, robo.dados_conta)][:limite]
    else:
        fila = escolher(antes, rascunho, robo.dados_conta)

    relatorio = {"inicio": datetime.now().isoformat(timespec="seconds"), "executor": config.get("executor", "robo_musica"),
                 "conta": conta, "modo": "GRAVAR" if gravar else "SIMULAR", "rascunhos_antes": len(antes),
                 "pausados_preservados": [t for t in antes if pausado(t, robo.dados_conta)],
                 "itens": [], "sucesso": True}
    destino = pasta / "relatorios" / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{conta.lstrip('@')}.json"
    try:
        for n, titulo in enumerate(fila):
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


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("comando", choices=["entrar", "mapear", "executar"])
    p.add_argument("--conta", required=True)
    p.add_argument("--rascunho", help="trecho do texto de um único rascunho")
    p.add_argument("--todos", action="store_true")
    p.add_argument("--gravar", action="store_true", help="salva de verdade; sem isto, apenas simula")
    p.add_argument("--limite", type=int, help="máximo de rascunhos no lote")
    p.add_argument("--config", default=str(PASTA / "config.json"))
    a = p.parse_args(argv)
    if a.comando == "executar" and bool(a.rascunho) == a.todos:
        p.error("use --rascunho OU --todos")
    if a.limite is not None and a.limite < 1:
        p.error("--limite precisa ser 1 ou mais")

    try:
        config = ler_json(a.config)
        if not config:
            raise Parar(f"Configuração não encontrada: {a.config}")
        if a.conta not in config["contas"]:
            raise Parar(f"Conta desconhecida. Opções: {', '.join(config['contas'])}")
        pasta_dados = Path(os.path.expandvars(config["pasta_dados"]))
        from playwright.sync_api import sync_playwright
        with Trava(pasta_dados / "robo.lock"), sync_playwright() as pw:
            contexto = abrir_navegador(pw, config, a.conta, pasta_dados)
            try:
                pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
                if a.comando in ("entrar", "mapear"):
                    pagina.goto(config["url_rascunhos"], wait_until="domcontentloaded")
                if a.comando == "entrar":
                    input(f"Entre na conta {a.conta} na janela aberta. Depois, aperte Enter aqui: ")
                    return 0
                if a.comando == "mapear":
                    mapear(pagina, pasta_dados, a.conta)
                    return 0
                relatorio = executar(config, a.conta, pagina, pasta_dados, a.rascunho, a.todos, a.gravar, a.limite)
            finally:
                contexto.close()
        print(json.dumps(relatorio, ensure_ascii=False, indent=2))
        return 0 if relatorio["sucesso"] else 1
    except Parar as erro:
        print(f"PARADO: {erro}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
