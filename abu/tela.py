"""Tela do ABU: cada passo no TikTok Studio Web. Todo valor escrito é relido na própria tela.

Seletores do mapa somente leitura de 28/12/2026 (config.json, "seletores"). Calendário, lista de horas e
envio de capa não foram mapeados por dentro: são achados pela estrutura e valem só se o resultado conferir.
"""
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from preparo import BRASILIA, PALAVRAS_COMUNS, Recusa, simples, so_letras

# Última barreira: o robô se recusa a clicar em qualquer elemento com estes textos.
PROIBIDO = re.compile(r"publicar|programar|agendar|\bpost\b|schedule|excluir|apagar|delete"
                      r"|vincular|adicionar\s+(produto|link)|autoriza|descartar|discard|substituir|replace|favoritar", re.I)
# Botões cujo texto inteiro é este ("Continuar editando?", sair, "+ Adicionar" produto...).
ROTULO_PROIBIDO = re.compile(r"\W*(continuar|sair|adicionar|duplicar|remover)\W*", re.I)
# O botão final muda de nome (Publicar/Programar/Agendar); por isso também é barrado pelo código da tela.
BOTAO_FINAL = '[data-e2e="post_video_button"]'
SINAIS_DE_BLOQUEIO = re.compile(r"captcha|verifique para continuar|verify to continue"
                                r"|arraste o controle|drag the slider", re.I)
# Avisos de novidade do Studio: só fecha quando o único botão com texto é um destes e nada no aviso pede uma decisão.
FECHAR_AVISO = re.compile(r"\W*(entendi|entendido|ok|ok,? entendi|certo|fechar|got it|close)\W*", re.I)
AVISO_SERIO = re.compile(r"termos|\bterms|pol[ií]tic|policy|concord|agree|aceit|accept|consent|permiss|permit|autoriz|pagamento|payment"
                         r"|cobran|taxa de (servi|comiss)|viola|suspen|(foi|está|será) restri|exclu[ií]|exclus[ãa]o|delet|descart|discard"
                         r"|apag|remov|perd|\blos[et]|\berro\b|falh|n[ãa]o (foi|é) poss|sair|confirm|regras|diretriz|\?", re.I)
MESES = ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro",
         "outubro", "novembro", "dezembro")
MARCACOES = {"divulgacao": True, "sua_marca": False, "conteudo_marca": True, "ia": True, "publico_18": False}
PASS, LIMITE, ERRO_VERIF = "PASS", "LIMITE_10_DIA_ATINGIDO", "ERRO_APOS_RETENTATIVA"
PROBLEMA, SEM_FIM = "PROBLEMA_DETECTADO", "NAO_CONCLUIDA_NO_PRAZO"


class Parar(Exception):
    """Condição que impede a conta inteira de seguir."""


class FalhaNoItem(Exception):
    """Falha em um passo deste rascunho."""


# --- leitura de textos da tela ----------------------------------------------
def mesmo_texto(titulo, descricao, exato=False):
    """O título da lista é o começo da descrição, às vezes cortado com reticências.

    exato: compara tudo o que a lista mostra (achar um rascunho). Sem ele, bastam as primeiras
    60 letras iguais (suspeitar de duplicidade)."""
    a, b = so_letras(titulo), so_letras(descricao)
    tamanho = min(len(a), len(b)) if exato else min(len(a), len(b), 60)
    return tamanho >= 15 and a[:tamanho] == b[:tamanho]


def pausado(titulo, dados_conta):
    return any(so_letras(p) in so_letras(titulo) for p in dados_conta.get("pausados", []))


def ler_data(texto):
    """'3 de jan de 2027' -> (2027, 1, 3)."""
    achado = re.search(r"(\d{1,2}) de ([a-z]{3})[a-z]*\.? de (\d{4})", simples(texto))
    meses = [m[:3] for m in MESES]
    return (int(achado[3]), meses.index(achado[2]) + 1, int(achado[1])) if achado and achado[2] in meses else None


def data_da_publicacao(texto, agora):
    """'28 de dez, 21:30 (GMT-3) Sao Paulo': sem ano, vale o ano que deixa a data mais perto de hoje."""
    achado = re.search(r"(\d{1,2}) de ([a-z]{3})[a-z]*\.?(?: de (\d{4}))?,? (\d{1,2}):(\d\d)", simples(texto))
    meses = [m[:3] for m in MESES]
    if not achado or achado[2] not in meses:
        return None
    opcoes = []
    for ano in [int(achado[3])] if achado[3] else [agora.year - 1, agora.year, agora.year + 1]:
        try:
            opcoes.append(datetime(ano, meses.index(achado[2]) + 1, int(achado[1]), int(achado[4]),
                                   int(achado[5]), tzinfo=BRASILIA))
        except ValueError:
            pass  # 29 de fevereiro em ano comum
    return min(opcoes, key=lambda d: abs(d - agora), default=None)


def segundos_da_faixa(texto):
    achado = re.match(r"\s*(\d{1,2}):(\d\d)(?::(\d\d))?", texto)
    if not achado:
        return None
    partes = [int(p) for p in achado.groups() if p]
    return sum(p * 60 ** i for i, p in enumerate(reversed(partes)))


def classificar(texto):
    """Traduz a mensagem de uma verificação. None quer dizer: ainda em andamento ou sem resposta."""
    t = simples(texto)
    if "nenhum problema encontrado" in t:
        return PASS
    if re.search(r"em andamento|verificando|aguarde|levara? (cerca|ate|alguns)|verificaremos|analisaremos|ha possive(l|is)"
                 r"|^se (houver|for|forem) ", t):  # andamento ou texto explicativo, não um resultado
        return None
    if "limite" in t and re.search(r"atingi|exced|esgot|alcanc", t):
        return LIMITE
    if re.search(r"deu errado|tente (de novo|novamente)|tentar (de novo|novamente)", t):
        return ERRO_VERIF
    if re.search(r"(problemas?|viola\w+|direitos autorais) (de [\w ]{3,30} )?(foi |foram )?(encontrad|detectad|identificad)"
                 r"|(encontramos|detectamos|identificamos) |sera (silenciad|restrit|removid)|(foi|esta) (silenciad|restrit)", t):
        return PROBLEMA
    return None


# Acha, entre os elementos do seletor, o que está mais perto do rótulo.
PELO_ROTULO = """([seletor, rotulo]) => {
  const limpo = s => (s || '').trim().toLowerCase(), r = limpo(rotulo);
  let melhor = null, menor = 9, empate = false;
  for (const e of document.querySelectorAll(seletor)) {
    let p = e, n = 0;
    while (p && n < 8 && !(p.innerText || '').split('\\n').some(l => limpo(l).startsWith(r))) { p = p.parentElement; n++; }
    if (!p || n >= 8) continue;
    if (n < menor) { melhor = e; menor = n; empate = false; } else if (n === menor) empate = true;
  }
  return empate ? null : melhor;
}"""
LIGADO = """e => {
  if (e.type === 'checkbox' || e.type === 'radio') return e.checked;
  if (e.hasAttribute('aria-checked')) return e.getAttribute('aria-checked') === 'true';
  const i = e.querySelector('input'); if (i) return i.checked;
  const a = e.querySelector('[aria-checked]'); return a ? a.getAttribute('aria-checked') === 'true' : null;
}"""
# Painel do calendário: sobe da grade até o bloco que mostra mês e ano.
CALENDARIO = """([grade, meses]) => {
  const g = [...document.querySelectorAll(grade)].find(e => e.getClientRects().length); if (!g) return null;
  const limpo = s => s.normalize('NFKD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
  for (let p = g, n = 0; p && n < 6; p = p.parentElement, n++) {
    const t = limpo(p.innerText), m = meses.findIndex(x => t.includes(x)), a = t.match(/(?<!\\d)20\\d\\d(?!\\d)/);
    if (m >= 0 && a) return {mes: m + 1, ano: +a[0], painel: n};
  }
  return null;
}"""
SETA_SEGUINTE = """([grade, sobe]) => {
  const g = [...document.querySelectorAll(grade)].find(e => e.getClientRects().length); let p = g;
  for (let i = 0; i < sobe; i++) p = p.parentElement;
  const setas = [...p.querySelectorAll('button,[role=button]')].filter(b =>
    !g.contains(b) && b.getClientRects().length && !/[a-z0-9]/i.test(b.innerText || ''));
  return setas.sort((a, b) => b.getBoundingClientRect().x - a.getBoundingClientRect().x)[0] || null;
}"""
DIA = """([grade, dia]) => {
  const g = [...document.querySelectorAll(grade)].find(e => e.getClientRects().length); if (!g) return null;
  const iguais = [...g.querySelectorAll('*')].filter(e => !e.children.length && e.textContent.trim() === String(dia)
    && !e.closest('[disabled],[aria-disabled=true],[data-disabled=true]'));
  return (dia <= 15 ? iguais[0] : iguais[iguais.length - 1]) || null;
}"""
# Lista de horas: um item "19:30" ou duas colunas (horas à esquerda, minutos à direita).
HORA = """([campo, hora, minuto, parte]) => {
  const f = document.querySelector(campo);
  const folhas = [...document.querySelectorAll('*')].filter(e => !e.children.length && e.getClientRects().length
    && /^\\d\\d(:\\d\\d)?$/.test(e.textContent.trim()) && !f.contains(e) && !e.closest('.Picker__value'));
  const inteira = folhas.find(e => e.textContent.trim() === hora + ':' + minuto);
  if (inteira) return parte === 'hora' ? inteira : null;
  const x = e => Math.round(e.getBoundingClientRect().x + e.getBoundingClientRect().width / 2);
  const colunas = {};
  for (const e of folhas.filter(e => e.textContent.trim().length === 2)) (colunas[Math.round(x(e) / 20)] ||= []).push(e);
  const grandes = Object.keys(colunas).map(Number).sort((a, b) => a - b).map(k => colunas[k]).filter(c => c.length >= 6);
  if (grandes.length !== 2) return null;
  return grandes[parte === 'hora' ? 0 : 1].find(e => e.textContent.trim() === (parte === 'hora' ? hora : minuto)) || null;
}"""
# O aviso que está por cima da tela: seus botões com texto, o texto todo e se há campos para preencher.
AVISO = """() => {
  const visivel = e => e.getClientRects().length > 0;
  for (const b of [...document.querySelectorAll('button,[role=button]')].filter(visivel)) {
    const r = b.getBoundingClientRect(), topo = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (!topo || !b.contains(topo) || !(b.innerText || '').trim()) continue;
    let caixa = null;  // a caixa mais de fora: o rodapé sozinho esconderia o texto e os outros botões
    for (let p = b.parentElement; p && p !== document.body; p = p.parentElement)
      if (p.matches('[role=dialog],[role=alertdialog],[aria-modal=true]') || getComputedStyle(p).position === 'fixed') caixa = p;
    if (!caixa || caixa.querySelector('input:not([type=checkbox]),textarea,select,[contenteditable=true],[data-e2e=post_video_button],'
      + '[data-e2e=save_draft_button]')) continue;
    const todos = [...caixa.querySelectorAll('button,[role=button],a')].filter(visivel), botoes = todos.filter(e => (e.innerText || '').trim());
    if (botoes.length === 1) return {botao: b, texto: caixa.innerText.trim(), xis: todos.length > 1};
  }
  return null;
}"""
# O que está por cima do elemento, se houver.
POR_CIMA = """e => { const r = e.getBoundingClientRect(), c = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return c && !e.contains(c) && !c.contains(e) ? (c.innerText || c.className || c.tagName || 'outra janela') : ''; }"""
# Enquanto o robô digita, nenhuma tecla aciona botão de uma janela que apareça no meio.
PRENDER_TECLAS = """e => { window.__abu_teclas && window.__abu_teclas();
  const g = v => { if (!e.contains(v.target) && v.target.closest && v.target.closest('button,a,input,[role=button],[role=dialog],[aria-modal=true]')) {
    v.preventDefault(); v.stopImmediatePropagation(); } };
  for (const t of ['keydown', 'keypress', 'keyup']) window.addEventListener(t, g, true);
  window.__abu_teclas = () => { for (const t of ['keydown', 'keypress', 'keyup']) window.removeEventListener(t, g, true); delete window.__abu_teclas; }; }"""
IMAGEM = """e => [...e.querySelectorAll('img'), ...e.querySelectorAll('*'), e].map(x => x.currentSrc || x.src
  || (getComputedStyle(x).backgroundImage.match(/url\\((.+)\\)/) || [])[1]).filter(Boolean)[0] || ''"""
# Só a estrutura dos elementos visíveis: sem cookies, senhas ou parâmetros de endereço.
COLETOR = """() => {
  const nomes = ['id','role','type','accept','aria-label','aria-checked','aria-selected','title','placeholder',
    'data-e2e','data-tt','data-testid','data-icon','data-state'];
  return [...document.querySelectorAll('*')].filter(e => {
    const r = e.getBoundingClientRect();
    if (e.type === 'password') return false;
    if (e.type === 'file') return true;
    if (!r.width || !r.height) return false;
    return e.matches('button,a,input,[role],[aria-label],[data-e2e],[data-tt],[data-testid]')
      || (e.children.length === 0 && e.textContent.trim());
  }).slice(0, 4000).map(e => {
    const r = e.getBoundingClientRect(), a = {};
    for (const n of nomes) if (e.getAttribute(n)) a[n] = e.getAttribute(n).slice(0, 80);
    const pais = []; let p = e.parentElement;
    for (let i = 0; p && i < 5; i++, p = p.parentElement)
      pais.push(p.tagName.toLowerCase() + '.' + String(p.getAttribute('class') || '').slice(0, 100));
    return {tag: e.tagName.toLowerCase(), classe: String(e.getAttribute('class') || '').slice(0, 160),
      texto: (e.innerText || '').trim().slice(0, 80), atributos: a, pais,
      area: [r.x, r.y, r.width, r.height].map(Math.round)};
  });
}"""


class Estudio:
    def __init__(self, config, conta, pagina, pasta_dados):
        self.cfg, self.conta, self.pagina = config, conta, pagina
        self.dados_conta = config["contas"][conta]
        self.sel = config["seletores"]
        self.pasta = Path(pasta_dados)
        self.tempos = {"tela": 30, "curto": 5, "pausa": 1.5, "upload": 420, "processar": 150, "verificar": 240,
                       "favoritos": 12, "rolar": 8, "reler": 10, "titular": 600, **config.get("tempos_s", {})}
        self.prazo = float("inf")  # Execucao define: nenhuma espera passa do tempo total da execução
        self.conta_conferida = False
        self.avisos_fechados = []
        self.destravados = 0  # avisos resolvidos, pelo robô ou pelo titular: vale tentar o passo de novo
        self.titular = None  # função que chama o titular na janela preta; None = ninguém por perto
        self.pausado = 0  # segundos esperando o titular: não contam no tempo da execução
        pagina.set_default_timeout(self.tempos["tela"] * 1000)

    # --- utilidades -------------------------------------------------------
    def pausa(self, vezes=1):
        self.pagina.wait_for_timeout(self.tempos["pausa"] * 1000 * vezes)

    def esperar(self, condicao, segundos, motivo):
        """Repete a leitura até dar verdadeiro e devolve o valor lido."""
        fim = min(time.monotonic() + segundos, self.prazo)
        while True:
            valor = condicao()
            if valor:
                return valor
            if time.monotonic() > fim:
                raise FalhaNoItem(motivo + (" (tempo total da execução esgotado)" if fim == self.prazo else ""))
            self.pagina.wait_for_timeout(200)

    def estavel(self, ler, segundos):
        """Lê até obter duas vezes seguidas o mesmo valor não vazio; no fim do tempo, devolve o último."""
        fim, antes = time.monotonic() + segundos, None
        while True:
            valor = ler()
            if valor and valor == antes or time.monotonic() > fim:
                return valor
            antes = valor
            self.pausa()

    def clicar(self, elemento, conteudo=False):
        """conteudo=True: o alvo é o campo de texto ou um clipe, cujo texto é livre (legenda, nome da música)."""
        rotulo = elemento.inner_text()
        texto = " ".join(filter(None, [rotulo, elemento.get_attribute("aria-label"), elemento.get_attribute("title")]))
        if not conteudo and (PROIBIDO.search(texto) or ROTULO_PROIBIDO.fullmatch(rotulo)):
            raise Parar(f"Clique proibido bloqueado: {texto.strip()[:80]!r}")
        if elemento.evaluate("(e, s) => !!e.closest(s) || !!e.querySelector(s)", BOTAO_FINAL):
            raise Parar("Clique proibido bloqueado: botão final de publicação")
        self.agir(elemento, elemento.click, f"clicar em {texto.strip()[:60]!r}")

    def agir(self, elemento, acao, o_que):
        """Faz a ação do mouse. Se algo estiver por cima, fecha o aviso ou pede ao titular, e tenta de novo."""
        antes = self.destravados
        try:
            return acao()
        except Exception:
            self.conferir_tela()
            if self.destravados > antes:  # era só um aviso do TikTok na frente
                return self.agir(elemento, acao, o_que)
            por_cima = " ".join(str(elemento.evaluate(POR_CIMA)).split())[:200]
            if por_cima and self.pedir_ao_titular(lambda: not elemento.evaluate(POR_CIMA), por_cima):
                return self.agir(elemento, acao, o_que)
            raise FalhaNoItem(f"Não consegui {o_que}" + (f": está coberto por {por_cima[:120]!r}. Mande a foto da tela" if por_cima else ""))

    def pedir_ao_titular(self, resolvido, texto):
        """Um aviso que o robô não pode fechar: quem decide é o titular, e o robô continua de onde estava."""
        if not self.titular or not self.tempos["titular"]:
            return False
        self.foto("esperando_o_titular")
        self.titular(f"O TikTok abriu um aviso que eu não posso fechar: {texto[:200]!r}\n"
                     "    Feche VOCÊ esse aviso na janela do navegador e não mexa em mais nada. Eu continuo sozinho.")
        inicio, certo = time.monotonic(), False
        while not certo and time.monotonic() - inicio < self.tempos["titular"]:
            self.pagina.wait_for_timeout(300)
            certo = resolvido()
        parado = time.monotonic() - inicio
        self.pausado += parado
        self.prazo += parado
        self.titular(None)
        self.destravados += certo
        return certo

    def todos(self, nome):
        return self.pagina.locator(self.sel[nome])

    def unico(self, nome, dentro=None, visivel=True):
        achados = (dentro or self.pagina).locator(self.sel[nome])
        antes = self.destravados
        try:
            achados.first.wait_for(state="visible" if visivel else "attached")
        except Exception:
            self.conferir_tela()
            if self.destravados > antes:
                return self.unico(nome, dentro, visivel)
            raise FalhaNoItem(f"'{nome}' não apareceu na tela")
        if achados.count() != 1:
            raise FalhaNoItem(f"Esperava 1 elemento para '{nome}', encontrei {achados.count()}")
        return achados

    def achar(self, codigo, argumentos, o_que):
        elemento = self.pagina.evaluate_handle(codigo, argumentos).as_element()
        if not elemento:
            raise FalhaNoItem(f"Não encontrei {o_que}")
        return elemento

    def conferir_tela(self):
        """Login, captcha ou uma janela que o robô não conhece."""
        if "/login" in self.pagina.url:
            raise Parar("Sessão sem login. Abra o ABU.bat de novo e entre na conta quando ele pedir.")
        if SINAIS_DE_BLOQUEIO.search(self.pagina.locator("body").inner_text()):
            if not self.pedir_ao_titular(lambda: not SINAIS_DE_BLOQUEIO.search(self.pagina.locator("body").inner_text()),
                                         "verificação de segurança do TikTok"):
                raise Parar("O TikTok pediu verificação. Resolva manualmente; o robô não tenta contornar.")
        self.fechar_avisos()
        janela = self.pagina.locator(f"{self.sel['janela']} >> visible=true")

        def fechou():
            self.fechar_avisos()  # a janela pode estar ainda entrando ou saindo da tela
            return not janela.count()
        if not janela.count():
            return
        try:
            self.esperar(fechou, self.tempos["curto"], "")
        except FalhaNoItem:
            if self.pedir_ao_titular(lambda: not janela.count(), " ".join(janela.first.inner_text().split())):
                return
            raise FalhaNoItem(f"Janela inesperada: {' '.join(janela.first.inner_text().split())[:200]!r}")

    def fechar_avisos(self):
        """Fecha avisos de novidade do TikTok. Qualquer janela que peça uma decisão fica para o titular."""
        while len(self.avisos_fechados) < 5:
            achado = self.pagina.evaluate_handle(AVISO)
            botao = achado.get_property("botao").as_element() if achado.json_value() else None
            if not botao:
                return
            texto = " ".join(achado.get_property("texto").json_value().split())
            rotulo = botao.inner_text().strip()
            so_ok = re.fullmatch(r"\W*ok\W*", rotulo, re.I) and achado.get_property("xis").json_value()  # X e OK: parece confirmação
            if not FECHAR_AVISO.fullmatch(rotulo) or AVISO_SERIO.search(texto) or so_ok or len(texto) <= len(rotulo) + 5:
                return
            self.foto("aviso_do_tiktok")
            self.avisos_fechados.append(texto[:200])
            self.destravados += 1
            botao.click()
            try:
                self.esperar(lambda: not botao.is_visible(), self.tempos["curto"], "")
            except FalhaNoItem:
                raise FalhaNoItem(f"Um aviso do TikTok não fechou: {texto[:120]!r}")

    def foto(self, nome):
        limpo = re.sub(r"\W+", "_", nome)[:60]
        destino = self.pasta / "evidencias" / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{limpo}.png"
        destino.parent.mkdir(parents=True, exist_ok=True)
        self.pagina.screenshot(path=str(destino))
        return str(destino)

    def foto_capa(self, nome):
        """Só a capa, já carregada: as fotos da tela inteira não a mostram, porque a página está rolada."""
        area = self.unico("area_capa")
        carregada = "e => { const i = e.querySelector('img'); return !i || i.complete && i.naturalWidth > 0; }"
        try:
            self.esperar(lambda: area.evaluate(carregada), self.tempos["curto"], "")
        except FalhaNoItem:
            pass  # a foto mostra o que houver
        destino = self.pasta / "evidencias" / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{re.sub(r'\W+', '_', nome)[:60]}.png"
        destino.parent.mkdir(parents=True, exist_ok=True)
        area.screenshot(path=str(destino))
        return str(destino)

    def retrato(self, nome):
        """Na falha: foto e estrutura da tela, para calibrar o robô sem repetir o mapeamento."""
        foto = self.foto(nome)
        Path(foto).with_suffix(".json").write_text(
            json.dumps(self.pagina.evaluate(COLETOR), ensure_ascii=False, indent=1), encoding="utf-8")
        return foto

    # --- conta ------------------------------------------------------------
    def abrir_menu_da_conta(self):
        """Clica na foto do perfil (canto superior direito) até o menu aparecer."""
        perfil = self.todos("conta_logada")
        for seletor in self.sel["botao_avatar"]:
            candidatos = self.pagina.locator(seletor)
            for i in reversed(range(min(candidatos.count(), 6))):
                area = candidatos.nth(i).bounding_box()
                largura = self.pagina.evaluate("innerWidth")
                if not area or area["y"] > 120 or area["x"] < largura / 2:
                    continue
                self.clicar(candidatos.nth(i))
                try:
                    perfil.first.wait_for(state="visible", timeout=self.tempos["curto"] * 1000)
                    return True
                except Exception:
                    self.pagina.keyboard.press("Escape")
        return False

    def conferir_conta(self, menu_aberto=False):
        if not menu_aberto and not self.abrir_menu_da_conta():
            raise Parar("Não consegui abrir o menu do perfil para confirmar a conta")
        perfil = self.todos("conta_logada")
        achadas = {(perfil.nth(i).get_attribute("href") or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1]
                   for i in range(perfil.count())}
        if achadas != {self.conta}:
            raise Parar(f"Conta errada: esperava {self.conta}, a tela mostra {sorted(achadas)}" + (
                ". Feche os outros perfis do navegador e deixe aberto só o que está nesta conta"
                if self.dados_conta.get("meu_navegador") else ""))
        self.pagina.keyboard.press("Escape")
        if self.pagina.evaluate("new Date().getTimezoneOffset()") != 180:
            raise Parar("O computador não está no horário de Brasília (GMT-3)")

    # --- listas -----------------------------------------------------------
    def anunciado(self, aba):
        """Número ao lado do nome da aba ('Rascunhos 18'). None se não aparece inteiro ('1,2 mil')."""
        achado = re.search(aba + r"\D{0,3}(\d+)(?![\d.,KkMm])", self.pagina.locator("body").inner_text())
        return int(achado[1]) if achado else None

    def rolar(self, linhas, aba, vezes, basta=lambda: False):
        """Rola até ter tudo o que a aba anuncia, até `basta`, ou até a lista parar de crescer."""
        for _ in range(vezes):
            antes, total = linhas.count(), self.anunciado(aba)
            if total is not None and antes >= total or basta():
                return
            linhas.last.scroll_into_view_if_needed()
            try:
                self.esperar(lambda: linhas.count() > antes, self.tempos["rolar"], "")
            except FalhaNoItem:
                return

    def rascunhos(self):
        """Abre a lista e devolve os títulos, na ordem da tela."""
        self.pagina.goto(self.cfg["url_rascunhos"], wait_until="domcontentloaded")
        linhas = self.todos("linha_rascunho")
        try:
            linhas.first.wait_for(state="visible")
        except Exception:
            self.conferir_tela()
            raise Parar("A lista de rascunhos não apareceu. A tela pode ter mudado.")
        self.conferir_tela()
        if not self.conta_conferida:
            self.conferir_conta()
            self.conta_conferida = True
        self.rolar(linhas, "Rascunhos", 50)
        for _ in range(3):  # o número da aba pode demorar um pouco para se atualizar
            titulos = [linhas.nth(i).locator(self.sel["titulo_rascunho"]).first.inner_text().strip()
                       for i in range(linhas.count())]
            anunciado = self.anunciado("Rascunhos")
            if anunciado is None or anunciado == len(titulos):
                return titulos
            self.pausa(2)
        raise Parar(f"A tela anuncia {anunciado} rascunhos, mas só consegui ler {len(titulos)}")

    def publicacoes(self, agora):
        """Títulos e datas das publicações dos últimos 21 dias e agendadas; e se a leitura chegou até lá."""
        self.pagina.goto(self.cfg["url_publicacoes"], wait_until="domcontentloaded")
        linhas = self.todos("linha_publicacao")
        try:
            linhas.first.wait_for(state="visible")
        except Exception:
            self.conferir_tela()
            raise FalhaNoItem("A lista de publicações não apareceu; não dá para descartar duplicidade")

        def alcancou():
            data = data_da_publicacao(linhas.last.inner_text(), agora)
            return data and data < agora - timedelta(days=21)
        self.rolar(linhas, "Publicações", self.cfg.get("paginas_de_publicacoes", 20), alcancou)
        completa = alcancou() or self.anunciado("Publicações") == linhas.count()
        return [(linhas.nth(i).locator(self.sel["titulo_publicacao"]).first.inner_text(),
                 data_da_publicacao(linhas.nth(i).inner_text(), agora)) for i in range(linhas.count())], bool(completa)

    def abrir_rascunho(self, posicao, titulo):
        """Abre pelo lápis e devolve o ID. A lista precisa ter acabado de ser lida por rascunhos()."""
        if pausado(titulo, self.dados_conta):
            raise Parar(f"Rascunho pausado, não será aberto: {titulo[:60]!r}")
        linha = self.todos("linha_rascunho").nth(posicao)
        if linha.locator(self.sel["titulo_rascunho"]).first.inner_text().strip() != titulo:
            raise FalhaNoItem("A lista mudou de ordem; nada foi aberto")
        self.clicar(self.unico("abrir_rascunho", linha))
        self.unico("descricao")
        self.detalhes_prontos()
        self.estavel(self.descricao, self.tempos["curto"])  # os campos podem chegar depois da tela
        numeros = set(re.findall(r"(?<!\d)\d{11,13}(?!\d)", self.pagina.url))
        if len(numeros) != 1:
            raise FalhaNoItem(f"O endereço não mostra um único ID de rascunho: {sorted(numeros)}")
        return numeros.pop()

    # --- detalhes ---------------------------------------------------------
    def detalhes_prontos(self):
        self.esperar(lambda: self.todos("descricao").count() == 1 and self.todos("salvar_rascunho").count() == 1
                     and self.todos("salvar_rascunho").is_enabled()
                     and self.todos("salvar_rascunho").get_attribute("aria-disabled") != "true",
                     self.tempos["processar"], "A tela Detalhes não ficou pronta a tempo")
        self.conferir_tela()
        mais = self.pagina.get_by_text("Exibir mais", exact=True)
        if mais.count() == 1 and mais.is_visible():
            self.clicar(mais)
            self.pausa()

    def carregar_video(self, caminho):
        self.pagina.goto(self.cfg["url_upload"], wait_until="domcontentloaded")
        # O aviso "Continuar editando?" pode estar na tela: seus botões nunca são tocados.
        entrada = self.unico("arquivo_video", visivel=False)
        self.conferir_tela()
        entrada.set_input_files(caminho)
        nome = Path(caminho).name

        def situacao():
            texto = self.pagina.locator("body").inner_text()
            if re.search(r"falha (ao|no) (enviar|carregar|envio)|não foi possível (enviar|carregar)", texto, re.I):
                raise FalhaNoItem("O TikTok informou falha no envio do vídeo")
            enviado = re.search(r"Enviado\s*\([^)]*\)", texto)
            return enviado and nome in texto and enviado[0]
        enviado = self.esperar(situacao, self.tempos["upload"], "O envio do vídeo não chegou a 100% a tempo")
        self.detalhes_prontos()
        return enviado

    def descricao(self):
        blocos = self.unico("descricao").locator("[data-block]")
        linhas = [blocos.nth(i).evaluate("e => e.textContent") for i in range(blocos.count())]
        return "\n".join(linhas).replace("\xa0", " ").replace("\ufeff", "").rstrip()

    def contador(self):
        return int(re.match(r"\s*(\d+)", self.unico("contador").inner_text())[1])

    def escrever_descricao(self, texto):
        campo = self.unico("descricao")
        campo.evaluate(PRENDER_TECLAS)
        try:
            return self._digitar_descricao(campo, texto)
        finally:
            self.pagina.evaluate("window.__abu_teclas && window.__abu_teclas()")

    def _digitar_descricao(self, campo, texto):
        def no_campo():
            return campo.evaluate("e => e.contains(document.activeElement)")
        for tentativa in (1, 2, 3):
            self.clicar(campo, conteudo=True)
            self.pagina.keyboard.press("Control+A")
            self.pagina.keyboard.press("Backspace")
            self.pausa()
            if self.descricao():
                continue
            for n, linha in enumerate(texto.split("\n")):
                if not no_campo():
                    break
                if n:
                    self.pagina.keyboard.press("Enter")
                for palavra in re.findall(r"\S+\s*", linha):
                    if not no_campo():  # uma janela tomou o teclado: para, trata a tela e recomeça
                        break
                    # O espaço depois da hashtag fecha a lista de sugestões sem escolher nenhuma.
                    self.pagina.keyboard.type(palavra if palavra[-1].isspace() or "#" not in palavra else palavra + " ",
                                              delay=self.cfg.get("ritmo_digitacao_ms", 15))
            self.pausa()
            if self.descricao() == texto and self.contador() > 0:
                return
            self.conferir_tela()
        raise FalhaNoItem(f"A Descrição não ficou igual ao texto aprovado: {self.descricao()[:120]!r}")

    def capa(self):
        return self.unico("area_capa").evaluate(IMAGEM)

    def trocar_capa(self, caminho):
        # Primeiro espera a imagem automática assentar: ela não pode ser confundida com a capa enviada.
        antes = self.estavel(self.capa, self.tempos["curto"])
        self.conferir_tela()
        area = self.unico("area_capa")
        self.agir(area, area.hover, "passar o mouse na capa")
        self.clicar(self.unico("editar_capa"))
        botoes = self.todos("botoes_capa")
        botoes.first.wait_for(state="visible")
        previa = self.pagina.locator(self.sel["envio_capa"])

        def mostrada():
            return previa.first.evaluate(IMAGEM) if previa.count() else ""
        inicial = self.estavel(mostrada, self.tempos["curto"])
        entrada = self.pagina.locator('input[type="file"][accept*="image"], ' + self.sel["envio_capa"] + ' input[type="file"]')
        if entrada.count() == 1:
            entrada.set_input_files(caminho)
        else:
            with self.pagina.expect_file_chooser(timeout=self.tempos["curto"] * 1000) as escolha:
                self.clicar(self.unico("envio_capa"))
            escolha.value.set_files(caminho)
        self.esperar(lambda: mostrada() not in ("", inicial), self.tempos["tela"], "A capa enviada não apareceu no editor")
        self.estavel(mostrada, self.tempos["curto"])
        self.clicar(botoes.filter(has_text=re.compile(r"^\s*Salvar\s*$")))
        self.esperar(lambda: not botoes.count() or not botoes.first.is_visible(), self.tempos["tela"],
                     "O editor de capa não fechou")
        self.esperar(lambda: self.capa() not in ("", antes), self.tempos["tela"], "A capa não mudou na tela Detalhes")
        self.detalhes_prontos()

    # --- formulário -------------------------------------------------------
    def chave(self, nome):
        if nome in ("divulgacao", "ia", "verificar_musica", "verificar_conteudo"):
            return self.unico(nome)
        lugar, rotulo = {"sua_marca": ("caixa_marca", "Sua marca"), "conteudo_marca": ("caixa_marca", "Conteúdo de marca"),
                         "publico_18": ("publico_18", "Controle de público")}[nome]
        return self.achar(PELO_ROTULO, [self.sel[lugar], rotulo], f"a opção {rotulo!r}")

    def ligado(self, nome):
        if nome in ("sua_marca", "conteudo_marca") and not self.todos("caixa_marca").count():
            return False  # as caixas só existem com a divulgação ligada
        valor = self.chave(nome).evaluate(LIGADO)
        if valor is None:
            raise FalhaNoItem(f"Não consegui ler se '{nome}' está ligado")
        return valor

    def ligar(self, nome, valor):
        if self.ligado(nome) != valor:
            self.clicar(self.chave(nome))
            self.pausa()
            self.conferir_tela()
            self.esperar(lambda: self.ligado(nome) == valor, self.tempos["curto"], f"'{nome}' não mudou")

    def marcar(self):
        for nome, valor in MARCACOES.items():
            self.ligar(nome, valor)

    def horario(self):
        """(data, hora) programadas na tela, ou (None, None) se a opção Programar não está marcada."""
        if not self.unico("opcao_programar", visivel=False).is_checked():
            return None, None
        textos = self.todos("valor_horario").all_inner_texts()
        data = next(filter(None, map(ler_data, textos)), None)
        hora = next((t.strip() for t in textos if re.fullmatch(r"\s*\d\d:\d\d\s*", t)), None)
        return data, hora

    def programar(self, momento):
        """Marca a OPÇÃO Programar e escolhe data e hora. O botão final não é tocado."""
        quero = (momento.year, momento.month, momento.day), f"{momento:%H:%M}"
        opcao = self.unico("opcao_programar", visivel=False)
        if not opcao.is_checked():
            # Único ponto que passa por fora de clicar(): o seletor só alcança o rádio, nunca o botão.
            opcao.evaluate("""e => { if (e.tagName !== 'INPUT' || e.type !== 'radio' || e.value !== 'schedule')
                throw new Error('não é a opção Programar'); (e.closest('label') || e).click(); }""")
            self.pausa()
            self.conferir_tela()
            self.esperar(opcao.is_checked, self.tempos["curto"], "A opção Programar não ficou marcada")
        if self.horario()[0] != quero[0]:
            self._escolher_data(momento)
            self.esperar(lambda: self.horario()[0] == quero[0], self.tempos["curto"],
                         f"A data na tela não ficou {momento:%d/%m/%Y}")
        if self.horario()[1] != quero[1]:
            self._escolher_hora(momento)
            self.esperar(lambda: self.horario()[1] == quero[1], self.tempos["curto"],
                         f"A hora na tela não ficou {momento:%H:%M}")
        if self.horario() != quero:
            raise FalhaNoItem(f"O horário na tela é {self.horario()}, não {quero}")

    def sem_data(self):
        """Volta para a opção que não programa nada, para o rascunho nunca ficar com uma data pela metade."""
        self.pagina.keyboard.press("Escape")
        self.pausa()
        opcao = self.unico("opcao_programar", visivel=False)
        opcao.evaluate("""e => { const caixa = e.closest('[data-e2e="schedule_container"]') || document,
            outras = [...caixa.querySelectorAll('input[type=radio]')].filter(x => x !== e);
            if (outras.length !== 1 || outras[0].value === 'schedule') throw new Error('não achei a opção sem data');
            (outras[0].closest('label') || outras[0]).click(); }""")
        self.pausa()
        self.conferir_tela()
        if opcao.is_checked() or self.horario() != (None, None):
            raise FalhaNoItem("Não consegui tirar a data que ficou errada")

    def _escolher_data(self, momento):
        grade = self.sel["calendario"]
        self.clicar(self.unico("campo_data"))
        self.pagina.locator(grade).first.wait_for(state="visible")
        self.pausa()
        for _ in range(3):
            visto = self.pagina.evaluate(CALENDARIO, [grade, MESES])
            if not visto:
                raise FalhaNoItem("Não consegui ler o mês do calendário")
            faltam = (momento.year - visto["ano"]) * 12 + momento.month - visto["mes"]
            if not faltam:
                break
            if faltam < 0:
                raise FalhaNoItem("O calendário está além da data pedida")
            self.clicar(self.achar(SETA_SEGUINTE, [grade, visto["painel"]], "a seta do próximo mês"))
            self.pausa()
        else:
            raise FalhaNoItem("O calendário não chegou ao mês pedido")
        self.clicar(self.achar(DIA, [grade, momento.day], f"o dia {momento.day} no calendário"))
        self.pausa()
        if self.pagina.locator(grade).first.is_visible():
            self.pagina.keyboard.press("Escape")
            self.pausa()

    def _escolher_hora(self, momento):
        self.clicar(self.unico("campo_hora"))
        self.pausa()
        argumentos = [self.sel["campo_hora"], f"{momento:%H}", f"{momento:%M}"]
        self.clicar(self.achar(HORA, [*argumentos, "hora"], f"a hora {momento:%H} na lista"))
        self.pausa()
        if self.horario()[1] != f"{momento:%H:%M}":
            self.clicar(self.achar(HORA, [*argumentos, "minuto"], f"o minuto {momento:%M} na lista"))
            self.pausa()
        self.pagina.keyboard.press("Escape")
        self.pausa()

    # --- verificações -----------------------------------------------------
    def textos_das_verificacoes(self):
        texto = self.pagina.locator("body").inner_text()
        achado = re.search(r"verificação de direitos autorais de música(.*?)verificação de conteúdo simples(.*)",
                           texto, re.I | re.S)
        if not achado:
            raise FalhaNoItem("A área Verificações não apareceu")
        fim = re.split(r"\n\s*(?:Salvar rascunho|Agendar|Programar|Publicar|Descartar)\s*(?:\n|$)", achado[2])[0]
        return {"verificar_musica": " ".join(achado[1].split()), "verificar_conteudo": " ".join(fim.split())}

    def verificar(self, prazo=None):
        """Liga as duas verificações e devolve {nome: (resultado, texto da tela)}."""
        fim = time.monotonic() + min(prazo or 1e9, self.tempos["verificar"])
        repetida, recusadas, suspeita = set(), {}, {}

        def acionar(nome):
            try:
                self.ligar(nome, True)
            except FalhaNoItem:  # com a cota do dia esgotada, o botão pode se recusar a ligar
                texto = self.textos_das_verificacoes()[nome]
                if classificar(texto) != LIMITE:
                    raise
                recusadas[nome] = (LIMITE, texto)
        acionar("verificar_musica")
        acionar("verificar_conteudo")
        while True:
            lidos = {n: (classificar(t), t) for n, t in self.textos_das_verificacoes().items()} | recusadas
            for n, (resultado, texto) in lidos.items():
                if resultado == PROBLEMA:  # só vale se a mesma mensagem continuar na tela
                    desde = suspeita.setdefault((n, texto), time.monotonic())
                    if time.monotonic() - desde < 2 * self.tempos["pausa"]:
                        lidos[n] = (None, texto)
                if resultado != ERRO_VERIF or n in repetida:
                    continue
                repetida.add(n)  # no máximo uma nova tentativa por verificação
                botoes = self.pagina.get_by_text("Tentar novamente", exact=True)
                if botoes.count():
                    self.clicar(botoes.first if n == "verificar_musica" else botoes.last)
                else:
                    self.ligar(n, False)
                    acionar(n)
                self.pausa(2)
                lidos[n] = (None, "")
            if all(resultado for resultado, _ in lidos.values()):
                return lidos
            if time.monotonic() > fim:
                return {n: (r or SEM_FIM, t) for n, (r, t) in lidos.items()}
            self.pagina.wait_for_timeout(500)

    def estado(self):
        """Tudo o que se compara antes e depois. Não muda nada na tela."""
        data, hora = self.horario()
        return {"descricao": self.descricao(), "capa": bool(self.capa()), "data": list(data) if data else None,
                "hora": hora, **{n: self.ligado(n) for n in MARCACOES},
                **{n: self.ligado(n) for n in ("verificar_musica", "verificar_conteudo")}}

    # --- editor de áudio --------------------------------------------------
    def abrir_sons(self):
        self.clicar(self.unico("botao_sons"))
        self.unico("clipe_video")
        pronta = """([c, m]) => !document.querySelector(c) && [...document.querySelectorAll(m)].some(e =>
            getComputedStyle(e).backgroundImage !== 'none')"""
        self.esperar(lambda: self.pagina.evaluate(pronta, [self.sel["carregando"], self.sel["miniatura"]]),
                     self.tempos["processar"], "A linha do tempo não terminou de carregar")
        # A contagem só vale se for igual duas vezes, com a linha do tempo já carregada.
        primeira = self.todos("barra_musica").count()
        self.pausa(2)
        if self.todos("barra_musica").count() != primeira or primeira > 1:
            raise Recusa("RECONCILIACAO_NECESSARIA", "a linha do tempo mostra mais de uma música ou não ficou estável")
        return primeira

    def volume(self, nome):
        self.clicar(self.unico(nome), conteudo=True)
        self.pausa()
        campo = self.unico("campo_db")
        texto = campo.input_value().replace("−", "-").replace(",", ".")
        if not re.fullmatch(r"\s*-?\d+(\.\d+)?\s*(dB)?\s*", texto):
            raise FalhaNoItem(f"Não consegui ler o volume: {texto!r}")
        return float(re.search(r"-?\d+(\.\d+)?", texto).group())

    def ajustar_volume(self, nome, valor):
        outro = "clipe_video" if nome == "barra_musica" else "barra_musica"
        for tecla in ("Enter", "Tab"):  # o mapa não provou qual das duas aplica o valor
            if self.volume(nome) == valor:
                return
            campo = self.unico("campo_db")
            self.agir(campo, campo.click, "clicar no campo de volume")
            campo.press("Control+A")
            campo.press_sequentially(f"{valor:g}")
            campo.press(tecla)
            self.pausa()
            if self.todos(outro).count():
                self.clicar(self.unico(outro), conteudo=True)  # sair e voltar: só assim a leitura prova que o valor ficou
                self.pausa()
        if self.volume(nome) != valor:
            raise FalhaNoItem(f"O volume não ficou em {valor:g} dB")

    def ler_audio(self):
        barra = self.unico("barra_musica").inner_text().strip()
        return {"barra": barra, "musica_db": self.volume("barra_musica"), "original_db": self.volume("clipe_video")}

    def favorita(self, duracao):
        """Primeira faixa da aba Favoritos com pelo menos a duração do vídeo. Nenhuma outra aba é usada."""
        aba = self.unico("aba_favoritos")
        self.clicar(aba)
        self.esperar(lambda: aba.get_attribute("aria-selected") == "true", self.tempos["curto"],
                     "A aba Favoritos não ficou ativa")
        itens = self.todos("item_favorito")
        try:
            itens.first.wait_for(state="visible", timeout=self.tempos["favoritos"] * 1000)
        except Exception:
            return None, "a aba Favoritos está vazia"
        curtas = []
        for i in range(itens.count()):
            item = itens.nth(i)
            detalhe = item.locator(self.sel["detalhe_faixa"]).first.inner_text()
            faixa = {"id": item.get_attribute("data-item-id"), "segundos": segundos_da_faixa(detalhe),
                     "titulo": item.locator(self.sel["titulo_faixa"]).first.inner_text().strip(),
                     "artista": detalhe.split("·", 1)[-1].strip()}
            if faixa["segundos"] and faixa["segundos"] >= duracao:
                return faixa, None
            curtas.append(f"{faixa['titulo']} ({detalhe.split('·')[0].strip()})")
        return None, f"nenhuma favorita cobre {duracao:.0f} s de vídeo: {', '.join(curtas)}"

    def incluir_faixa(self, faixa):
        if self.todos("barra_musica").count():
            raise FalhaNoItem("Já existe música na linha do tempo; não incluo outra")
        item = self.pagina.locator(f"{self.sel['painel_favoritos']} [data-item-id=\"{faixa['id']}\"]")
        item.scroll_into_view_if_needed()
        self.agir(item, item.hover, "passar o mouse na música")
        self.clicar(self.unico("mais_favorito", item))
        self.unico("barra_musica")
        self.pausa(2)
        barra = self.unico("barra_musica")
        if so_letras(barra.inner_text()) and so_letras(faixa["titulo"]) not in so_letras(barra.inner_text()):
            raise FalhaNoItem(f"A barra mostra outra faixa: {barra.inner_text().strip()[:60]!r}")

    def conferir_duracao(self):
        """A música não pode passar do fim do vídeo, senão aumentaria a duração da publicação."""
        video, musica = (self.unico(n).bounding_box() for n in ("clipe_video", "barra_musica"))
        if musica["x"] + musica["width"] > video["x"] + video["width"] + 5:
            raise FalhaNoItem("A música ficou mais longa que o vídeo")

    def fechar_sons(self, salvar):
        self.clicar(self.unico("salvar_editor" if salvar else "cancelar_editor"))
        self.esperar(lambda: not self.todos("clipe_video").count(), self.tempos["tela"], "O editor de áudio não fechou")
        self.detalhes_prontos()

    # --- gravação ---------------------------------------------------------
    def salvar_rascunho(self):
        botao = self.unico("salvar_rascunho")
        if simples(botao.inner_text()) != "salvar rascunho":
            raise Parar(f"O botão de salvar mudou de nome: {botao.inner_text()[:40]!r}")
        self.clicar(botao)
        # Quem decide se salvou é a releitura da lista e do rascunho, não esta espera.
        try:
            self.esperar(lambda: self.todos("linha_rascunho").count() or not self.todos("descricao").count(),
                         self.tempos["tela"], "")
        except FalhaNoItem:
            pass
        self.pausa(2)


def repetido_em_48h(titulo, momento, produto, slot):
    """'igual' se o texto traz o nome inteiro do produto; 'parecido' se traz o termo principal e mais um."""
    if not momento or abs(momento - slot) >= timedelta(hours=48):
        return None
    if so_letras(produto) in so_letras(titulo):
        return "igual"
    termos = [x for x in re.findall(r"[a-z0-9]+", simples(produto)) if len(x) >= 3 and x not in PALAVRAS_COMUNS]
    palavras = re.findall(r"[a-z0-9]+", simples(titulo))
    achados = {x for x in termos if any(w.startswith(x.rstrip("s") or x) for w in palavras)}
    return "parecido" if termos and termos[0] in achados and len(achados) >= 2 else None
