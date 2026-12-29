#!/usr/bin/env python3
"""ABU — robô de inclusão de rascunhos do TikTok Studio Web. Sem IA e sem tokens.

Monta o rascunho completo a partir da pasta oficial do slot, salva como rascunho, reabre e confere.
Nunca publica, agenda em definitivo, vincula produto, autoriza anúncio, exclui ou descarta.

Comandos:
  entrar    abre o navegador do robô para o login manual da conta (--conta)
  conferir  confere uma ordem e a pasta do slot, sem abrir o navegador nem gravar nada (--arquivo)
  executar  executa uma ordem: um item, inclusão ou revisão (--arquivo)
  liberar   libera uma trava (--conta --tipo) ou conclui uma ordem interrompida (--ordem-id --existe); só o titular
  versao    mostra o código que identifica exatamente este pacote

Códigos de saída: 0 = ok, 1 = falha neste item, 2 = parada: não siga com outros itens desta conta.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent


def pacote_sha256(pasta=PASTA, config=None):
    """Identifica programa e configuração juntos: mudou um byte de qualquer um, muda o código."""
    resumo = hashlib.sha256()
    programas = {a.relative_to(pasta).as_posix(): a for a in Path(pasta).rglob("*.py")}  # subpasta também é carregada
    for nome, arquivo in [*sorted(programas.items()), ("config", Path(config or Path(pasta) / "config.json"))]:
        resumo.update(f"{nome}\0{hashlib.sha256(arquivo.read_bytes()).hexdigest()}\n".encode())
    return resumo.hexdigest()


class Trava:
    """Impede duas execuções simultâneas. O sistema a libera mesmo se o processo morrer."""

    def __init__(self, caminho):
        self.caminho = Path(caminho)

    def __enter__(self):
        from tela import Parar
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
    for arquivo in [*Path(pasta).glob("*.png"), *Path(pasta).glob("*.json")]:
        if arquivo.stat().st_mtime < limite:
            arquivo.unlink()


# --- conferência sem tela ---------------------------------------------------
def planejar(config, pasta_dados, arquivo, sha=None):
    import preparo
    plano = preparo.preparar(preparo.ler_ordem(arquivo, sha), config)
    preparo.Diario(pasta_dados).conferir(plano)
    plano["disco_livre_gib"] = preparo.conferir_disco(
        Path(pasta_dados).anchor or "/", config["regras"].get("disco_minimo_gib", 10))
    return plano


def recusado(erro):
    return {"situacao": erro.codigo, "motivos": erro.motivos, "parada_geral": erro.parada}


def conferir(config, pasta_dados, arquivo, sha=None):
    """Ensaio sem tela: diz se o item seguiria e mostra o que seria escrito."""
    import preparo
    try:
        return {"situacao": "PRONTO", **planejar(config, pasta_dados, arquivo, sha)}
    except preparo.Recusa as recusa:
        return recusado(recusa)
    except Exception as erro:  # a fila precisa sempre de uma resposta legível
        return {"situacao": "ERRO", "motivos": [f"{type(erro).__name__}: {erro}"], "parada_geral": False}


# --- execução de um item ----------------------------------------------------
class Execucao:
    """Um item, do começo ao fim. `etapa` diz onde parou; `codigos` e `pendencias` vão para o relatório."""

    def __init__(self, config, plano, estudio, diario, pacote):
        self.cfg, self.plano, self.tela, self.diario = config, plano, estudio, diario
        self.arquivo_prova, self.pacote = Path(estudio.pasta) / "homologacao.json", pacote
        self.inclusao = plano["tipo"] == "INCLUSAO"
        self.momento = datetime.fromisoformat(plano["programar_para"]) if plano["programar_para"] else None
        self.comeco = time.monotonic()
        self.etapa, self.salvou, self.iniciou = "início", False, False
        self.codigos, self.pendencias, self.evidencias, self.tempos = list(plano["estados"]), [], [], {}
        self.r = {"ordem_id": plano["ordem_id"], "tipo": plano["tipo"], "conta": plano["conta"], "sku": plano["sku"],
                  "versao": plano["versao"], "produto": plano["produto"], "slot": plano["slot"], "modo": plano["modo"],
                  "gravar": plano["gravar"], "avisos": plano["avisos"]}

    def em(self, etapa):
        self.tempos[self.etapa] = round(time.monotonic() - self.comeco - sum(self.tempos.values()), 1)
        self.etapa = etapa

    def foto(self, nome):
        self.evidencias.append(self.tela.foto(f"{self.plano['ordem_id']}_{nome}"))

    def pendencia(self, codigo, texto):
        if codigo not in self.codigos:
            self.codigos.append(codigo)
        self.pendencias.append(texto)

    def sobra(self):
        return self.cfg.get("tempo_maximo_s", 780) - (time.monotonic() - self.comeco)

    def pode(self, correcao):
        return self.inclusao or correcao in self.plano["correcoes"]

    # Piloto: o primeiro item do dia, por conta e fluxo, com este mesmo pacote.
    def homologado(self):
        import preparo
        prova = (preparo.ler_json(self.arquivo_prova) or {}).get(f"{self.plano['conta']} {self.plano['tipo']}", {})
        hoje = datetime.now(preparo.BRASILIA).date().isoformat()
        return prova.get("dia") == hoje and prova.get("pacote") == self.pacote

    def homologar(self):
        import preparo
        provas = preparo.ler_json(self.arquivo_prova) or {}
        provas[f"{self.plano['conta']} {self.plano['tipo']}"] = {
            "dia": datetime.now(preparo.BRASILIA).date().isoformat(), "pacote": self.pacote, "ordem": self.plano["ordem_id"]}
        preparo.gravar_json(self.arquivo_prova, provas)

    # --- antes de escrever
    def inventario(self):
        import tela as t
        from preparo import BRASILIA, Recusa
        self.em("inventário")
        titulos = self.tela.rascunhos()
        sumidos = [p for p in self.tela.dados_conta.get("pausados", [])
                   if not any(t.pausado(x, {"pausados": [p]}) for x in titulos)]
        if sumidos:  # sem reconhecer o pausado, ele poderia ser aberto por engano
            raise t.Parar(f"Não reconheci na lista os rascunhos pausados {sumidos}. Ajuste 'pausados' no config.json")
        self.antes = self.r["contagem_antes"] = len(titulos)
        texto = self.plano["trecho_atual"] or self.plano["descricao"]
        iguais = [i for i, x in enumerate(titulos) if t.mesmo_texto(x, texto, exato=not self.inclusao)]
        if not self.inclusao:
            if not iguais:
                raise Recusa("PULADO_NAO_ESTA_EM_RASCUNHOS", "nenhum rascunho da lista tem o texto deste item")
            if len(iguais) > 1:
                raise Recusa("RECONCILIACAO_NECESSARIA", f"{len(iguais)} rascunhos têm o mesmo texto")
            return iguais[0], titulos[iguais[0]]
        if self.antes >= 50:
            raise Recusa("RECONCILIACAO_NECESSARIA", "a conta já tem 50 rascunhos", parada=True)
        if iguais:
            raise Recusa("RECONCILIACAO_NECESSARIA", "já existe um rascunho com este texto; use uma ordem de REVISAO")
        self.em("duplicidade")
        slot = self.momento or datetime.fromisoformat(self.plano["slot"])
        for titulo, quando in self.tela.publicacoes(datetime.now(BRASILIA)):
            if t.mesmo_texto(titulo, texto):
                raise Recusa("RECONCILIACAO_NECESSARIA", f"já existe publicação ou agendamento com este texto ({quando})")
            if t.repetido_em_48h(titulo, quando, self.plano["produto"], slot):
                raise Recusa("ELEGIBILIDADE_DIVERGENTE", f"mesmo produto a menos de 48 h nesta conta ({quando:%d/%m %Hh%M})")

    # --- escrita na tela
    def musica(self):
        """Abre Sons, inclui ou confere a faixa e fecha. Devolve True se mudou algo."""
        tela, alvo = self.tela, (float(self.cfg["volume_musica_db"]), float(self.cfg["volume_original_db"]))
        self.em("música")
        existe, mudou, faixa = tela.abrir_sons(), False, None
        self.r["musica"] = musica = {"origem": "preexistente" if existe else None}
        if not existe and self.pode("musica"):
            faixa, motivo = tela.favorita(self.plano["duracao_s"])
            if faixa:
                tela.incluir_faixa(faixa)
                tela.conferir_duracao()
                musica.update(origem="Favoritos", **faixa)
                mudou = existe = True
            else:
                musica["motivo"] = motivo
        if faixa or self.pode("volume") and (existe or self.inclusao):
            antes = tela.ler_audio() if existe else {"original_db": tela.volume("clipe_video")}
            if existe and antes["musica_db"] != alvo[0]:
                tela.ajustar_volume("barra_musica", alvo[0])
                mudou = True
            if antes["original_db"] != alvo[1]:
                tela.ajustar_volume("clipe_video", alvo[1])
                mudou = True
        if existe:
            musica.update(tela.ler_audio())
        self.foto("sons")
        tela.fechar_sons(salvar=mudou)
        return mudou

    def formulario(self):
        """Capa, texto, música, marcações, horário e verificações, na ordem da tela. True se algo mudou."""
        import preparo
        tela, plano, mudou = self.tela, self.plano, False
        antes = self.r["estado_antes"] = None if self.inclusao else tela.estado()
        if self.pode("capa"):
            self.em("capa")
            tela.trocar_capa(plano["capa"])
            mudou = True
        if self.pode("descricao") and (self.inclusao or "".join(antes["descricao"].split()) != "".join(plano["descricao"].split())):
            self.em("descrição")
            tela.escrever_descricao(plano["descricao"])
            mudou = True
        texto, capa = tela.descricao(), tela.capa()
        if self.inclusao:  # as verificações rodam uma vez só, depois da música
            self.em("verificações: aguardar a música")
            for nome in ("verificar_musica", "verificar_conteudo"):
                tela.ligar(nome, False)
        audio = self.musica()
        mudou |= audio
        self.em("conferência após a música")
        if tela.descricao() != texto:
            raise self.falha("O editor de áudio alterou a Descrição")
        if not tela.capa() or (self.pode("capa") and audio and tela.capa() != capa):
            self.r["avisos"].append("a imagem da capa mudou de endereço depois da música; confira a foto")
        self.em("marcações")
        if self.pode("marcacoes"):
            mudou |= any(tela.ligado(n) != v for n, v in self.marcacoes().items())
            tela.marcar()
        if self.pode("horario"):
            self.em("horário")
            self.reconferir_janela()
            if self.momento:
                quero = ((self.momento.year, self.momento.month, self.momento.day), f"{self.momento:%H:%M}")
                mudou |= tela.horario() != quero
                tela.programar(self.momento)
        if self.inclusao or audio or self.pode("verificacoes"):
            self.em("verificações")
            if audio and not self.inclusao:
                for nome in ("verificar_musica", "verificar_conteudo"):
                    tela.ligar(nome, False)  # áudio novo: o resultado antigo não vale mais
            mudou |= not all(tela.ligado(n) for n in ("verificar_musica", "verificar_conteudo"))
            self.resultado_das_verificacoes(tela.verificar(self.sobra() - 180))
        self.foto("formulario")
        return mudou

    @staticmethod
    def marcacoes():
        from tela import MARCACOES
        return MARCACOES

    @staticmethod
    def falha(texto):
        from tela import FalhaNoItem
        return FalhaNoItem(texto)

    def resultado_das_verificacoes(self, lidos):
        self.r["verificacoes"] = {n: {"resultado": r, "texto": t[:300]} for n, (r, t) in lidos.items()}
        for nome, (resultado, texto) in lidos.items():
            if resultado != "PASS":
                self.pendencia(resultado, f"{nome}: {resultado} — {texto[:160]}")

    def reconferir_janela(self):
        import preparo
        if self.momento:
            minimo = self.cfg["regras"].get("antecedencia_minutos", 20)
            if (self.momento - datetime.now(preparo.BRASILIA)).total_seconds() < minimo * 60:
                self.momento = None
                self.pendencia("HORARIO_VENCIDO", "o horário venceu durante a execução")

    # --- depois de salvar
    def reencontrar(self, texto):
        import tela as t
        titulos = self.tela.rascunhos()
        self.r["contagem_depois"] = len(titulos)
        iguais = [i for i, x in enumerate(titulos) if t.mesmo_texto(x, texto, exato=True)]
        esperado = self.antes + (1 if self.inclusao and self.salvou else 0)
        if len(titulos) != esperado or len(iguais) != 1:
            return None
        self.foto("lista")
        return self.tela.abrir_rascunho(iguais[0], titulos[iguais[0]])

    def comprovar(self, texto, esperado):
        """Reabre o rascunho gravado e compara tudo com o que foi pedido."""
        from preparo import Recusa
        self.em("reabertura")
        achado = self.reencontrar(texto)
        if not achado or (self.plano["draft_id"] and achado != self.plano["draft_id"]):
            raise Recusa("RECONCILIACAO_NECESSARIA",
                         f"depois de salvar: contagem {self.antes} -> {self.r['contagem_depois']}, rascunho {achado}", parada=True)
        self.r["draft_id"] = achado
        self.codigos.append("RASCUNHO_SALVO")
        lido = self.r["estado_depois"] = self.tela.estado()
        self.foto("reaberto")
        diferentes = {n: {"esperado": v, "lido": lido[n]} for n, v in esperado.items() if lido[n] != v}
        if {"data", "hora"} & set(diferentes):
            self.pendencia("UI_NAO_PERSISTE_AGENDAMENTO", f"data e hora gravadas: {lido['data']} {lido['hora']}")
            diferentes = {n: v for n, v in diferentes.items() if n not in ("data", "hora")}
        self.em("reabertura: áudio")
        existe = self.tela.abrir_sons()
        musica = self.r["musica"]
        alvo = (float(self.cfg["volume_musica_db"]), float(self.cfg["volume_original_db"]))
        if existe:
            lido = self.tela.ler_audio()
            certo = (lido["musica_db"], lido["original_db"]) == alvo
            musica["reaberto"] = lido
            if certo and musica["origem"]:
                self.codigos.append("MUSICA_VALIDADA")
            elif musica["origem"] == "Favoritos":
                diferentes["volume"] = {"esperado": alvo, "lido": lido}
            else:
                self.pendencia("PENDENTE_MUSICA_HUMANA", f"música existente com volumes {lido}; ajuste não autorizado")
        elif musica["origem"]:
            diferentes["musica"] = {"esperado": musica, "lido": None}
        else:
            self.pendencia("PENDENTE_MUSICA_HUMANA", musica.get("motivo") or "inclusão de música não autorizada na ordem")
        self.foto("sons_reaberto")
        self.tela.fechar_sons(salvar=False)
        if diferentes:
            raise self.falha(f"O rascunho gravado não confere: {json.dumps(diferentes, ensure_ascii=False)}")
        self.pendencias.append("capa: conferir na foto se corresponde à CAPA.png (comparação automática não homologada)")

    def rodar(self):
        plano = self.plano
        if plano["modo"] == "LOTE" and plano["gravar"] and not self.homologado():
            from preparo import Recusa
            raise Recusa("PILOTO_NECESSARIO", "grave primeiro um item em modo PILOTO hoje, nesta conta e fluxo", parada=True)
        achado = self.inventario()
        self.diario.anotar(plano, "INTENCAO", contagem_antes=self.antes)
        self.iniciou = True
        if self.inclusao:
            self.em("envio do vídeo")
            self.r["envio"] = self.tela.carregar_video(plano["video"])
        else:
            self.em("abertura do rascunho")
            aberto = self.tela.abrir_rascunho(*achado)
            if aberto != plano["draft_id"]:
                from preparo import Recusa
                raise Recusa("RECONCILIACAO_NECESSARIA", f"o rascunho com este texto é o {aberto}, não o {plano['draft_id']}")
        mudou = self.formulario()
        esperado = self.tela.estado()
        if self.inclusao or self.pode("marcacoes"):
            errado = {n: esperado[n] for n, v in self.marcacoes().items() if esperado[n] != v}
            if errado:
                raise self.falha(f"Marcações fora do padrão antes de salvar: {errado}")
        if not plano["gravar"]:
            return self.provar_que_nada_mudou(achado[1])
        if not mudou:
            self.codigos.append("CONFERIDO_SEM_MUDANCA")
            self.r["draft_id"] = plano["draft_id"]
            return
        self.reconferir_janela()
        self.em("gravação")
        self.foto("antes_de_salvar")
        self.diario.anotar(plano, "PRE_SALVAMENTO")
        self.salvou = True
        self.tela.salvar_rascunho()
        self.comprovar(esperado["descricao"], esperado)
        if plano["modo"] == "PILOTO":
            self.homologar()

    def provar_que_nada_mudou(self, titulo):
        """Simulação de revisão: sai sem salvar, reabre e compara com o estado inicial."""
        self.em("prova da simulação")
        if self.reencontrar(titulo) != self.plano["draft_id"] or self.tela.estado() != self.r["estado_antes"]:
            raise self.falha("A simulação alterou o rascunho")
        musicas = self.tela.abrir_sons()
        self.tela.fechar_sons(salvar=False)
        if musicas and self.r["musica"]["origem"] != "preexistente":
            raise self.falha("A simulação alterou o rascunho: a música ficou salva")
        self.codigos.append("SIMULADO_OK")

    def executar(self):
        """Roda o item e devolve (relatório, código de saída). Nunca deixa uma exceção sem registro."""
        import preparo
        import tela as t
        saida, aberta = 0, False
        try:
            self.rodar()
        except Exception as erro:
            recusa = isinstance(erro, preparo.Recusa)
            saida = 2 if isinstance(erro, t.Parar) or (recusa and erro.parada) else 1
            self.codigos.append(erro.codigo if recusa else "ERRO")
            self.r["erro"] = {"etapa": self.etapa, "motivo": str(erro).split("\nCall log")[0][:600]}
            try:
                self.evidencias.append(self.tela.retrato(f"{self.plano['ordem_id']}_erro_{self.etapa}"))
            except Exception:
                pass  # navegador fechado: o motivo já está registrado
            if self.iniciou:
                # Depois do clique em salvar, sem prova, a ordem fica aberta até o titular conferir.
                aberta = "RASCUNHO_SALVO" not in self.codigos if self.salvou else not self.nada_foi_criado()
                if aberta and "RECONCILIACAO_NECESSARIA" not in self.codigos:
                    self.codigos.append("RECONCILIACAO_NECESSARIA")
                if self.inclusao or self.plano["modo"] == "PILOTO" or aberta:
                    self.diario.travar(self.plano["conta"], self.plano["tipo"],
                                       f"{self.plano['ordem_id']} parou em '{self.etapa}': {self.r['erro']['motivo'][:200]}")
                    saida = 2
        self.em("fim")
        self.r.update(codigos=self.codigos, pendencias=self.pendencias, evidencias=self.evidencias, tempos_s=self.tempos,
                      sucesso=not saida, so_do_titular=["vincular produto", "autorizar anúncio", "botão final Agendar/Publicar"],
                      fim=datetime.now(preparo.BRASILIA).isoformat(timespec="seconds"))
        if self.iniciou and not aberta:
            self.diario.anotar(self.plano, "FECHAMENTO", codigos=self.codigos, relatorio=self.r)
        destino = Path(self.tela.pasta) / "relatorios" / f"{self.plano['ordem_id']}.json"
        if destino.exists():
            destino = destino.with_name(f"{self.plano['ordem_id']}_{datetime.now():%Y%m%d_%H%M%S}.json")
        preparo.gravar_json(destino, self.r)
        return {**self.r, "arquivo": str(destino)}, saida

    def nada_foi_criado(self):
        """Falhou antes de salvar: relê a lista. Só com a mesma contagem se afirma que nada foi criado."""
        import preparo
        import tela as t
        try:
            titulos = self.tela.rascunhos()
            novo = self.inclusao and any(t.mesmo_texto(x, self.plano["descricao"]) for x in titulos)
            if len(titulos) == self.antes and not novo:
                self.r["contagem_depois"] = self.antes
                self.codigos.append(preparo.NAO_ENVIADO)
                return True
        except Exception:
            pass
        return False


# --- navegador --------------------------------------------------------------
def abrir_navegador(pw, config, conta, pasta_dados):
    perfil = Path(pasta_dados) / "perfis" / conta.lstrip("@")
    perfil.mkdir(parents=True, exist_ok=True)
    return pw.chromium.launch_persistent_context(
        str(perfil), channel=config["contas"][conta]["navegador"], headless=False, no_viewport=True,
        locale="pt-BR", args=["--start-maximized"])


def entrar(pagina, config, conta, pasta_dados, aguardar=input):
    """Login manual; ao final confirma a conta, para descobrir problemas com você presente."""
    from tela import Estudio
    pagina.goto(config["url_rascunhos"], wait_until="domcontentloaded")
    aguardar(f"Entre na conta {conta} na janela aberta. Quando vir a lista de rascunhos, aperte Enter aqui: ")
    print(f"Conta confirmada: {conta}. Rascunhos lidos: {len(Estudio(config, conta, pagina, pasta_dados).rascunhos())}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("comando", choices=["entrar", "conferir", "executar", "liberar", "versao"])
    p.add_argument("--conta")
    p.add_argument("--arquivo", help="arquivo JSON da ordem do item")
    p.add_argument("--arquivo-sha256", help="código da ordem autorizada; recusa se o arquivo mudou")
    p.add_argument("--pacote-sha256", help="código do pacote aprovado; recusa se o programa ou a configuração mudou")
    p.add_argument("--tipo", choices=["INCLUSAO", "REVISAO"], help="fluxo da trava (liberar)")
    p.add_argument("--ordem-id", help="ordem que ficou sem conclusão (liberar)")
    p.add_argument("--existe", choices=["sim", "nao"], help="o rascunho dessa ordem existe no TikTok? (liberar)")
    p.add_argument("--motivo", help="o que foi conferido antes de liberar")
    p.add_argument("--config", default=str(PASTA / "config.json"))
    a = p.parse_args(argv)
    if not sys.stdout.isatty():  # emojis e acentos não podem derrubar a execução pela fila
        sys.stdout.reconfigure(encoding="ascii", errors="backslashreplace")
        sys.stderr.reconfigure(encoding="ascii", errors="backslashreplace")

    if not Path(a.config).is_file():
        print(f"PARADO: Configuração não encontrada: {a.config}", file=sys.stderr)
        return 2
    pacote = pacote_sha256(config=a.config)  # antes de carregar qualquer outro módulo do pacote
    if a.pacote_sha256 is not None and pacote != a.pacote_sha256.lower():
        print("PARADO: O programa ou a configuração mudou depois da aprovação", file=sys.stderr)
        return 2
    if a.comando == "versao":
        print(pacote)
        return 0

    import preparo
    from tela import Estudio, Parar

    def mostrar(dados):
        print(json.dumps(dados, ensure_ascii=not sys.stdout.isatty(), indent=2))

    try:
        try:
            config = json.loads(Path(a.config).read_text(encoding="utf-8"))
        except ValueError:
            raise Parar(f"Configuração ilegível: {a.config}")
        pasta_dados = Path(os.path.expandvars(config["pasta_dados"]))
        if not pasta_dados.is_absolute():  # sem isto, travas e registros seriam procurados no lugar errado
            raise Parar(f"Pasta de dados inválida: {pasta_dados}")
        if a.comando == "liberar":
            diario = preparo.Diario(pasta_dados)
            if not a.motivo or not ((a.ordem_id and a.existe) or (a.conta in config["contas"] and a.tipo)):
                raise Parar("Informe --motivo e: --conta e --tipo (trava) ou --ordem-id e --existe (ordem interrompida)")
            feito = (diario.concluir(a.ordem_id, a.existe == "sim", a.motivo) if a.ordem_id
                     else diario.liberar(a.conta, a.tipo, a.motivo))
            if not feito:
                raise Parar("Não encontrei trava ou ordem interrompida com esses dados")
            print("Liberado")
            return 0
        if a.comando in ("conferir", "executar") and not (a.arquivo and Path(a.arquivo).is_file()):
            raise Parar(f"Arquivo da ordem não encontrado: {a.arquivo}")
        if a.comando == "conferir":
            resultado = conferir(config, pasta_dados, a.arquivo, a.arquivo_sha256)
            mostrar(resultado)
            return 0 if resultado["situacao"] == "PRONTO" else 2 if resultado["parada_geral"] else 1
        if a.comando == "entrar" and a.conta not in config["contas"]:
            raise Parar(f"Conta desconhecida. Opções: {', '.join(config['contas'])}")

        from playwright.sync_api import sync_playwright
        with Trava(pasta_dados / "robo.lock"):
            plano = planejar(config, pasta_dados, a.arquivo, a.arquivo_sha256) if a.comando == "executar" else None
            conta = plano["conta"] if plano else a.conta
            with sync_playwright() as pw:
                contexto = abrir_navegador(pw, config, conta, pasta_dados)
                try:
                    pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
                    if not plano:
                        entrar(pagina, config, conta, pasta_dados)
                        return 0
                    limpar_antigos(pasta_dados / "evidencias")
                    relatorio, saida = Execucao(config, plano, Estudio(config, conta, pagina, pasta_dados),
                                                preparo.Diario(pasta_dados), pacote).executar()
                finally:
                    contexto.close()
        mostrar(relatorio)
        return saida
    except preparo.Recusa as recusa:
        mostrar(recusado(recusa))
        return 2 if recusa.parada else 1
    except Parar as erro:
        print(f"PARADO: {erro}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
