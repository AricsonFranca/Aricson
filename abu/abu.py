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
import contextlib
import hashlib
import json
import os
import re
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent


def pacote_sha256(pasta=PASTA, config=None):
    """Identifica programa e configuração juntos: mudou um byte de qualquer um, muda o código."""
    resumo = hashlib.sha256()
    programas = {a.relative_to(pasta).as_posix(): a for a in Path(pasta).rglob("*.py")  # subpasta também é carregada
                 if a.relative_to(pasta).parts[0] != "testes"}  # os testes não são instalados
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
        try:
            if arquivo.stat().st_mtime < limite:
                arquivo.unlink()
        except OSError:
            pass  # em uso: fica para a próxima


# --- conferência sem tela ---------------------------------------------------
def planejar(config, pasta_dados, arquivo, sha=None):
    import preparo
    livre = preparo.conferir_disco(Path(pasta_dados).anchor or "/", config["regras"].get("disco_minimo_gib", 10))
    plano = preparo.preparar(preparo.ler_ordem(arquivo, sha), config)
    preparo.Diario(pasta_dados).conferir(plano)
    plano["disco_livre_gib"] = livre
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


def provado(arquivo, conta, tipo, correcoes, pacote):
    """O piloto vale no mesmo dia, para a mesma conta e fluxo, com este pacote e para o que ele chegou a fazer."""
    import preparo
    prova = (preparo.ler_json(arquivo) or {}).get(f"{conta} {tipo}", {})
    return (prova.get("dia"), prova.get("pacote")) == (datetime.now(preparo.BRASILIA).date().isoformat(), pacote) \
        and set(correcoes or []) <= set(prova.get("correcoes", []))


# --- execução de um item ----------------------------------------------------
class Execucao:
    """Um item, do começo ao fim. `etapa` diz onde parou; `codigos` e `pendencias` vão para o relatório."""

    RESERVA = 240  # segundos guardados para salvar, reabrir e conferir

    def __init__(self, config, plano, estudio, diario, pacote, comeco=None):
        self.cfg, self.plano, self.tela, self.diario = config, plano, estudio, diario
        self.arquivo_prova, self.pacote = Path(estudio.pasta) / "homologacao.json", pacote
        self.inclusao = plano["tipo"] == "INCLUSAO"
        self.momento = datetime.fromisoformat(plano["programar_para"]) if plano["programar_para"] else None
        self.comeco = comeco or time.monotonic()
        self.fim_previsto = self.comeco + config.get("tempo_maximo_s", 780)
        estudio.prazo = self.limite - self.RESERVA
        self.audio_antes = None
        self.sem_teste = []  # no ensaio: o que não chegou a ser exercitado
        self.etapa, self.salvou, self.iniciou = "início", False, False
        self.codigos, self.pendencias, self.evidencias, self.tempos = list(plano["estados"]), [], [], {}
        self.r = {"ordem_id": plano["ordem_id"], "tipo": plano["tipo"], "conta": plano["conta"], "sku": plano["sku"],
                  "versao": plano["versao"], "produto": plano["produto"], "slot": plano["slot"], "modo": plano["modo"],
                  "gravar": plano["gravar"], "avisos": plano["avisos"]}
        if "HORARIO_VENCIDO" in self.codigos and self.pode("horario"):
            self.pendencias.append(f"sem data programada: {plano['motivo_horario']}")
        elif "HORARIO_VENCIDO" in self.codigos:  # a revisão não mexe na data que já está no rascunho
            self.codigos.remove("HORARIO_VENCIDO")
            self.r["avisos"].append(f"{plano['motivo_horario']}; a data do rascunho não foi alterada")

    def em(self, etapa):
        self.tempos[self.etapa] = round(time.monotonic() - self.comeco - sum(self.tempos.values()), 1)
        self.etapa = etapa

    def foto(self, nome):
        self.evidencias.append(self.tela.foto(f"{self.plano['ordem_id']}_{nome}"))

    def pendencia(self, codigo, texto):
        if codigo not in self.codigos:
            self.codigos.append(codigo)
        self.pendencias.append(texto)

    def foto_capa(self, nome):
        self.evidencias.append(self.tela.foto_capa(f"{self.plano['ordem_id']}_{nome}"))
        return Path(self.evidencias[-1]).name

    @property
    def limite(self):
        return self.fim_previsto + self.tela.pausado

    def sobra(self):
        """Segundos até a hora de salvar, já descontada a reserva."""
        return self.limite - self.RESERVA - time.monotonic()

    def exigir_tempo(self, segundos):
        if self.sobra() < segundos:
            raise self.falha("Não há tempo para terminar com segurança; nada foi salvo")

    def pode(self, correcao):
        return self.inclusao or correcao in self.plano["correcoes"]

    # Piloto: o primeiro item do dia, por conta e fluxo, com este mesmo pacote.
    def homologado(self):
        return provado(self.arquivo_prova, self.plano["conta"], self.plano["tipo"], self.plano["correcoes"], self.pacote)

    def homologar(self):
        import preparo
        provas = preparo.ler_json(self.arquivo_prova) or {}
        chave, conta, tipo = f"{self.plano['conta']} {self.plano['tipo']}", self.plano["conta"], self.plano["tipo"]
        antes = provas.get(chave, {}).get("correcoes", []) if provado(self.arquivo_prova, conta, tipo, [], self.pacote) else []
        provas[chave] = {"dia": datetime.now(preparo.BRASILIA).date().isoformat(), "pacote": self.pacote,
                         "ordem": self.plano["ordem_id"], "correcoes": sorted({*antes, *self.plano["correcoes"]})}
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
        # O texto pode ter sido trocado depois da ficha: procura por todos os que o item já teve.
        atuais = self.plano["trecho_atual"] or []
        textos = [*([atuais] if isinstance(atuais, str) else atuais), self.plano["descricao"], self.plano["descricao_da_ficha"]]

        def conhecido(titulo, exato=False):
            return any(t.mesmo_texto(titulo, x, exato) for x in textos)
        iguais = [i for i, x in enumerate(titulos) if conhecido(x, exato=not self.inclusao)]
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
        publicadas, completa = self.tela.publicacoes(datetime.now(BRASILIA))
        self.r["publicacoes_lidas"] = len(publicadas)
        if not completa:
            self.r["avisos"].append(f"a busca de duplicidade leu só {len(publicadas)} publicações, menos de 21 dias")
        for titulo, quando in publicadas:
            if self.momento and quando and abs((quando - self.momento).total_seconds()) < 60:
                raise Recusa("ELEGIBILIDADE_DIVERGENTE", f"o horário {quando:%d/%m %H:%M} já está ocupado nesta conta por {titulo.strip()[:80]!r}")
            if conhecido(titulo):
                raise Recusa("RECONCILIACAO_NECESSARIA", f"já existe publicação ou agendamento com este texto ({quando})")
            repetido = t.repetido_em_48h(titulo, quando, self.plano["produto"], slot)
            if repetido == "parecido":
                self.pendencia("CONFERIR_48H", f"produto parecido a menos de 48 h: {titulo[:80]!r} ({quando:%d/%m %Hh%M})")
            if repetido == "igual" and self.plano["dispensa_48h"]:
                self.r["avisos"].append(f"mesmo produto a menos de 48 h ({quando:%d/%m %Hh%M}), dispensado pelo titular")
            elif repetido == "igual":
                raise Recusa("ELEGIBILIDADE_DIVERGENTE", f"mesmo produto a menos de 48 h nesta conta ({quando:%d/%m %Hh%M})")

    # --- escrita na tela
    def musica(self):
        """Abre Sons, inclui ou confere a faixa e fecha. Devolve True se mudou algo."""
        tela, alvo = self.tela, self.alvo()
        self.em("música")
        existe, mudou, faixa = tela.abrir_sons(), False, None
        self.r["musica"] = musica = {"origem": "preexistente" if existe else None}
        antes = self.audio_antes = tela.ler_audio() if existe else {"original_db": tela.volume("clipe_video")}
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
            if existe and antes.get("musica_db") != alvo[0]:
                tela.ajustar_volume("barra_musica", alvo[0])
                mudou = True
            if antes["original_db"] != alvo[1]:
                tela.ajustar_volume("clipe_video", alvo[1])
                mudou = True
        if not mudou:
            self.sem_teste.append("inclusão da música e tecla do volume" + (f" ({musica['motivo']})" if musica.get("motivo") else ""))
        musica.update(tela.ler_audio() if existe else {"original_db": tela.volume("clipe_video")})
        self.foto("sons")
        tela.fechar_sons(salvar=mudou)
        return mudou

    def formulario(self):
        """Capa, texto, música, marcações, horário e verificações, na ordem da tela. True se algo mudou."""
        import preparo
        tela, plano, mudou = self.tela, self.plano, False
        antes = self.r["estado_antes"] = None if self.inclusao else tela.estavel(tela.estado, tela.tempos["reler"])
        if self.pode("capa"):
            self.em("capa")
            tela.trocar_capa(plano["capa"])
            mudou = True
        if self.pode("descricao") and (self.inclusao or self.linhas(antes["descricao"]) != self.linhas(plano["descricao"])):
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
        if audio and capa.split("?")[0] != tela.estavel(tela.capa, tela.tempos["curto"]).split("?")[0]:
            if self.pode("capa"):  # o editor de áudio pode ter descartado a capa: aplica mais uma vez
                tela.trocar_capa(plano["capa"])
                self.r["avisos"].append("a capa mudou depois da música e foi reaplicada")
            else:
                self.pendencia("CAPA_ALTERADA", "a imagem da capa mudou depois da música; confira a foto")
        if not tela.capa() and (capa or self.inclusao):
            raise self.falha("A capa sumiu depois da música")
        self.foto_capa("capa")
        self.em("marcações")
        if self.pode("marcacoes"):
            mudou |= any(tela.ligado(n) != v for n, v in self.marcacoes().items())
            tela.marcar()
        if self.pode("horario"):
            self.em("horário")
            self.reconferir_janela(folga=5)  # para não vencer entre este ponto e a gravação
            if not self.momento or antes and (antes["data"], antes["hora"]) == (
                    [self.momento.year, self.momento.month, self.momento.day], f"{self.momento:%H:%M}"):
                self.sem_teste.append("calendário e lista de horas")
            if self.momento:
                quero = ((self.momento.year, self.momento.month, self.momento.day), f"{self.momento:%H:%M}")
                mudou |= tela.horario() != quero
                try:
                    tela.programar(self.momento)
                except Exception as erro:
                    from tela import Parar
                    if isinstance(erro, Parar) or not self.inclusao or not plano["gravar"]:
                        raise
                    self.foto("horario")  # o rascunho vale mesmo sem data: o titular marca ao agendar
                    tela.sem_data()
                    self.pendencia("SEM_DATA", f"salvei sem data; marque você {self.momento:%d/%m às %H:%M} ({str(erro)[:150]})")
                    self.momento = None
        if not plano["gravar"]:
            self.r["avisos"].append("verificações não simuladas, para não gastar o limite diário")
        elif self.inclusao or audio or self.pode("verificacoes"):
            self.em("verificações")
            if not self.inclusao:
                for nome in ("verificar_musica", "verificar_conteudo"):
                    tela.ligar(nome, False)  # o resultado antigo não vale: verifica de novo
            mudou |= not all(tela.ligado(n) for n in ("verificar_musica", "verificar_conteudo"))
            self.resultado_das_verificacoes(tela.verificar(max(1, self.sobra() - 20)))
        self.foto("formulario")
        return mudou

    @staticmethod
    def linhas(texto):
        """Compara letra a letra; só os espaços no fim de cada linha não contam."""
        return [linha.rstrip() for linha in texto.split("\n")]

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

    def reconferir_janela(self, folga=0):
        import preparo
        if self.momento:
            minimo = self.cfg["regras"].get("antecedencia_minutos", 20) + folga
            if (self.momento - datetime.now(preparo.BRASILIA)).total_seconds() < minimo * 60:
                self.momento = None
                self.pendencia("HORARIO_VENCIDO", "o horário venceu durante a execução")

    def divergencias(self, estado, audio):
        """O que está diferente do padrão e a ordem não mandou corrigir (ou não deu para corrigir)."""
        plano = self.plano
        trocados = plano["trecho_atual"] if not self.pode("descricao") else None
        aceitos = ([trocados] if isinstance(trocados, str) else trocados) or [plano["descricao"]]
        if self.linhas(estado["descricao"]) not in map(self.linhas, aceitos):
            self.pendencia("DESCRICAO_DIFERENTE", "a Descrição não é a da ficha ou da substituição aprovada")
        if self.momento and (estado["data"], estado["hora"]) != (
                [self.momento.year, self.momento.month, self.momento.day], f"{self.momento:%H:%M}"):
            self.pendencia("HORARIO_DIFERENTE", f"data e hora no rascunho: {estado['data']} {estado['hora']}")
        erradas = [n for n, v in self.marcacoes().items() if estado[n] != v]
        if erradas:
            self.pendencia("MARCACOES_DIFERENTES", f"fora do padrão: {', '.join(erradas)}")
        if "musica_db" not in audio:
            self.pendencia("PENDENTE_MUSICA_HUMANA", self.r["musica"].get("motivo") or "sem música; a ordem não pediu para incluir")
        elif (audio["musica_db"], audio["original_db"]) != self.alvo():
            self.pendencia("PENDENTE_MUSICA_HUMANA", f"música com {audio['musica_db']:g} dB e original com "
                                                     f"{audio['original_db']:g} dB; a ordem não pediu para ajustar")

    def alvo(self):
        return float(self.cfg["volume_musica_db"]), float(self.cfg["volume_original_db"])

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
        sem_cota = "LIMITE_10_DIA_ATINGIDO" in self.codigos

        def diferencas():
            lido = self.r["estado_depois"] = self.tela.estado()
            return {n: {"esperado": v, "lido": lido[n]} for n, v in esperado.items()
                    if lido[n] != v and not (sem_cota and n.startswith("verificar"))}
        try:  # um campo pode aparecer com atraso: só é diferença se continuar diferente
            self.tela.esperar(lambda: not diferencas(), self.tela.tempos["reler"], "")
        except self.erro_de_item():
            pass
        diferentes, lido = diferencas(), self.r["estado_depois"]
        self.foto("reaberto")
        foto = self.foto_capa("capa_reaberta")
        if {"data", "hora"} & set(diferentes) and not lido["data"]:
            self.pendencia("UI_NAO_PERSISTE_AGENDAMENTO", "o rascunho voltou sem data e hora")
            diferentes = {n: v for n, v in diferentes.items() if n not in ("data", "hora")}
        self.em("reabertura: áudio")
        musica, antes = self.r["musica"], self.r["musica"].get("barra")
        audio = self.tela.ler_audio() if self.tela.abrir_sons() else {"original_db": self.tela.volume("clipe_video")}
        musica["reaberto"] = audio
        ajustado = musica["origem"] == "Favoritos" or self.pode("volume")
        if antes is not None and audio.get("barra") != antes or antes is None and "barra" in audio:
            diferentes["musica"] = {"esperado": antes, "lido": audio.get("barra")}
        elif (audio.get("musica_db"), audio["original_db"]) != (musica.get("musica_db"), musica["original_db"]) or (
                ajustado and "barra" in audio and (audio["musica_db"], audio["original_db"]) != self.alvo()):
            diferentes["volume"] = {"esperado": musica.get("musica_db"), "lido": audio}
        elif "barra" in audio and (audio["musica_db"], audio["original_db"]) == self.alvo():
            if audio["barra"]:
                self.codigos.append("MUSICA_VALIDADA")
            else:
                self.pendencia("MUSICA_A_CONFERIR", "a tela não mostra o nome da faixa; confira a foto")
        self.foto("sons_reaberto")
        self.tela.fechar_sons(salvar=False)
        if diferentes:
            raise self.falha(f"O rascunho gravado não confere: {json.dumps(diferentes, ensure_ascii=False)}")
        if "UI_NAO_PERSISTE_AGENDAMENTO" in self.codigos:
            lido = {**lido, "data": esperado["data"], "hora": esperado["hora"]}  # já relatado
        self.divergencias(lido, audio)
        self.pendencias.append(f"capa: conferir se a foto {foto} corresponde à CAPA.png")

    @staticmethod
    def erro_de_item():
        from tela import FalhaNoItem
        return FalhaNoItem

    def rodar(self):
        plano = self.plano
        if plano["modo"] == "LOTE" and plano["gravar"] and not self.homologado():
            from preparo import Recusa
            raise Recusa("PILOTO_NECESSARIO", "grave primeiro um item em modo PILOTO hoje, nesta conta e fluxo", parada=True)
        achado = self.inventario()
        self.diario.anotar(plano, "INTENCAO", contagem_antes=self.antes)
        self.iniciou = True
        self.exigir_tempo(120)
        if self.inclusao:
            self.em("envio do vídeo")
            self.r["envio"] = self.tela.carregar_video(plano["video"])
        else:
            self.em("abertura do rascunho")
            aberto = self.tela.abrir_rascunho(*achado)
            self.capa_antes = self.foto_capa("capa_antes")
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
            self.divergencias(esperado, self.r["musica"])
            return
        tinha_data = self.pode("horario") and self.momento
        self.reconferir_janela()
        if tinha_data and not self.momento:
            raise self.falha("O horário venceu depois de preenchido; nada foi salvo")
        self.exigir_tempo(0)
        self.tela.prazo = self.limite
        self.em("gravação")
        self.foto("antes_de_salvar")
        self.diario.anotar(plano, "PRE_SALVAMENTO")
        self.salvou = True
        self.tela.salvar_rascunho()
        self.comprovar(esperado["descricao"], esperado)
        # O piloto só libera o lote se provou tudo o que o lote vai fazer.
        if plano["modo"] == "PILOTO":
            impedem = {"UI_NAO_PERSISTE_AGENDAMENTO", "SEM_DATA"} | ({"HORARIO_VENCIDO"} if self.pode("horario") else set()) | (
                {"PENDENTE_MUSICA_HUMANA", "MUSICA_A_CONFERIR"} if self.pode("musica") or self.pode("volume") else set())
            impedem &= set(self.codigos)
            if impedem:
                self.r["avisos"].append(f"este piloto não libera o lote: {', '.join(sorted(impedem))}")
            else:
                self.homologar()

    def provar_que_nada_mudou(self, titulo):
        """Simulação de revisão: sai sem salvar, reabre e compara com o estado inicial."""
        self.em("prova da simulação")
        if self.reencontrar(titulo) != self.plano["draft_id"]:
            raise self.falha("Reabri outro rascunho depois da simulação")
        antes = self.r["estado_antes"]
        try:  # um campo pode aparecer com atraso: só é diferença se continuar diferente
            self.tela.esperar(lambda: self.tela.estado() == antes, self.tela.tempos["reler"], "")
        except self.erro_de_item():
            agora = self.tela.estado()
            raise self.falha("A simulação alterou o rascunho: " + "; ".join(
                f"{n} era {antes[n]!r} e ficou {agora[n]!r}"[:150] for n in antes if antes[n] != agora[n]))
        audio = self.tela.ler_audio() if self.tela.abrir_sons() else {"original_db": self.tela.volume("clipe_video")}
        self.tela.fechar_sons(salvar=False)
        if audio != self.audio_antes:
            raise self.falha(f"A simulação alterou o rascunho: o áudio era {self.audio_antes} e ficou {audio}")
        self.pendencias.append(f"capa: conferir se a foto {self.foto_capa('capa_depois')} é a mesma de antes do ensaio "
                               f"({self.capa_antes})")
        self.pendencias += [f"não foi testado neste ensaio: {x}" for x in self.sem_teste]
        self.codigos.append("SIMULADO_OK")

    def executar(self):
        """Roda o item e devolve (relatório, código de saída). Nunca deixa uma exceção sem registro."""
        import preparo
        import tela as t
        saida, aberta = 0, False
        try:
            self.rodar()
        except Exception as erro:
            self.tela.prazo = self.limite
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
                    saida = 2
                    self.registrar(self.diario.travar, self.plano["conta"], self.plano["tipo"],
                                   f"{self.plano['ordem_id']} parou em '{self.etapa}': {self.r['erro']['motivo'][:200]}")
        self.em("fim")
        self.r["avisos"] = [*self.r["avisos"], *(f"fechei um aviso do TikTok: {x}" for x in self.tela.avisos_fechados)]
        self.r.update(codigos=self.codigos, pendencias=self.pendencias, evidencias=self.evidencias, tempos_s=self.tempos,
                      sucesso=not saida, so_do_titular=["vincular produto", "autorizar anúncio", "botão final Agendar/Publicar"],
                      fim=datetime.now(preparo.BRASILIA).isoformat(timespec="seconds"))
        if self.iniciou and not aberta:
            self.registrar(self.diario.anotar, self.plano, "FECHAMENTO", codigos=self.codigos, relatorio=self.r)
        destino = Path(self.tela.pasta) / "relatorios" / f"{self.plano['ordem_id']}.json"
        if destino.exists():
            destino = destino.with_name(f"{self.plano['ordem_id']}_{datetime.now():%Y%m%d_%H%M%S}.json")
        self.registrar(preparo.gravar_json, destino, self.r)
        if self.r.get("sem_registro"):  # o disco recusou: a conta para, e o relatório sai pelo menos na resposta
            saida, self.r["sucesso"] = 2, False
        return {**self.r, "arquivo": str(destino)}, saida

    def registrar(self, gravar, *dados, **campos):
        try:
            gravar(*dados, **campos)
        except Exception as erro:
            self.r.setdefault("sem_registro", []).append(f"{type(erro).__name__}: {erro}")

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
    try:
        return pw.chromium.launch_persistent_context(
            str(perfil), channel=config["contas"][conta]["navegador"], headless=False, no_viewport=True,
            locale="pt-BR", chromium_sandbox=True, args=["--start-maximized"])
    except Exception as erro:
        from tela import Parar
        nome = nomes_do_navegador(config["contas"][conta])[0]
        raise Parar(f"Não consegui abrir a janela do ABU no {nome}. Se houver uma janela dele aberta de antes, feche-a e tente de novo. "
                    f"Detalhe: {' '.join(str(erro).split())[:200]}")


LIGADOS = {}  # navegador do titular: uma conexão só por execução, para o Chrome pedir a autorização uma vez
JANELA_DO_ABU = set()  # contas em que o titular preferiu, nesta execução, a janela própria do robô


def nomes_do_navegador(dados):
    return ("Edge", "edge") if dados["navegador"] == "msedge" else ("Chrome", "chrome")


def endereco_do_navegador(dados):
    """Endereço que o navegador publica quando o titular marca a permissão. Explica o motivo quando não dá para usar."""
    from tela import Parar
    nome, inicio = nomes_do_navegador(dados)
    pasta = Path(dados.get("pasta_do_navegador") or Path(os.environ.get("LOCALAPPDATA", ""),
                 *(("Microsoft", "Edge") if nome == "Edge" else ("Google", "Chrome")), "User Data"))
    marcar = (f"No seu {nome}, digite na barra de endereço {inicio}://inspect/#remote-debugging e marque "
              "'Allow remote debugging for this browser instance' (Permitir depuração remota)")
    try:
        porta, caminho = (pasta / "DevToolsActivePort").read_text(encoding="utf-8").split()[:2]
        porta = int(porta)
    except (OSError, ValueError):
        raise Parar(f"A permissão está desmarcada. {marcar}")
    try:
        socket.create_connection(("127.0.0.1", porta), 5).close()
    except OSError:
        raise Parar(f"A permissão está marcada, mas o {nome} não está atendendo na porta {porta}. {marcar.replace("e marque", "desmarque e marque de novo")}")
    return f"ws://127.0.0.1:{porta}{caminho}"


def conectar(dados):
    """Usa o navegador que o titular já deixou aberto e autorizou. O ABU só trabalha na aba que ele mesmo abre."""
    from playwright.sync_api import sync_playwright
    from tela import Parar
    canal, nome = dados["navegador"], nomes_do_navegador(dados)[0]
    if canal in LIGADOS and LIGADOS[canal][1].is_connected():
        return LIGADOS[canal][1].contexts[0]
    desconectar()
    endereco = endereco_do_navegador(dados)
    pw = sync_playwright().start()
    try:
        navegador = pw.chromium.connect_over_cdp(endereco, is_local=True, no_defaults=True, timeout=120_000)
    except Exception as erro:
        pw.stop()
        if "<ws connected>" in str(erro):
            raise Parar(f"O {nome} aceitou, mas uma aba travada impediu a ligação. Feche as outras abas do {nome} e tente de novo")
        recusou = "403" in str(erro)
        raise Parar(f"O {nome} {'recusou a ligação' if recusou else 'não respondeu'}: a pergunta de permissão não foi aceita. Ela aparece "
                    f"dentro do {nome} e pode estar atrás desta janela preta. Clique em Permitir (Allow). "
                    f"Detalhe: {' '.join(str(erro).split())[:200]}")
    LIGADOS[canal] = pw, navegador
    return navegador.contexts[0]


TITULAR = None  # o assistente liga: chama a pessoa quando o robô encontra um aviso que só ela pode fechar


def na_frente(sim):
    """Windows: deixa a janela preta por cima do navegador enquanto espera a pessoa."""
    with contextlib.suppress(Exception):
        import ctypes
        janela = ctypes.windll.kernel32.GetConsoleWindow
        janela.restype = ctypes.c_void_p
        ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(janela()), ctypes.c_void_p(-1 if sim else -2), 0, 0, 0, 0, 0x13)


def chamar_titular(texto):
    """Fala na janela preta mesmo quando a saída do item está guardada para o relatório. None: a espera acabou."""
    with contextlib.suppress(Exception):
        print(f"\a\n>>> {texto}" if texto else "    Certo, continuando...", file=sys.__stdout__, flush=True)
    na_frente(bool(texto))


def perguntar(texto):
    na_frente(True)
    try:
        return input("\a" + texto)
    finally:
        na_frente(False)


def pedir_navegador(dados, conta, aguardar=perguntar):
    """Com o titular presente: liga no navegador dele, explicando o que falta. Não faz nada no perfil próprio do robô."""
    from tela import Parar
    if not dados.get("meu_navegador") or conta in JANELA_DO_ABU:
        return
    nome = nomes_do_navegador(dados)[0]
    while True:
        print(f"\nVou usar o seu {nome}. OLHE O {nome.upper()} AGORA: se ele perguntar, clique em Permitir (Allow).")
        try:
            conectar(dados)
            return
        except Parar as erro:
            print(f"\nNão consegui. {erro}")
        resposta = aguardar("\nEnter = tentar de novo | J = usar a janela própria do ABU (exige login nela) | P = parar: ").strip().upper()
        if resposta == "J":
            JANELA_DO_ABU.add(conta)
            return
        if resposta == "P":
            raise Parar(f"O {nome} não foi liberado. Nada foi feito")


def desconectar():
    """Solta o navegador do titular, que continua aberto com as abas dele."""
    while LIGADOS:
        try:
            LIGADOS.popitem()[1][0].stop()
        except Exception:
            pass  # navegador já fechado


@contextlib.contextmanager
def aba_do_robo(config, conta, pasta_dados):
    dados = config["contas"][conta]
    if dados.get("meu_navegador") and conta not in JANELA_DO_ABU:
        from tela import Parar
        try:
            pagina = conectar(dados).new_page()
        except Parar:
            raise
        except Exception:  # o navegador foi fechado e aberto de novo desde a última ligação
            desconectar()
            pagina = conectar(dados).new_page()
        try:
            yield pagina
        finally:
            with contextlib.suppress(Exception):
                pagina.close()
        return
    from playwright.sync_api import sync_playwright
    desconectar()  # só uma ligação do Playwright por vez
    with sync_playwright() as pw:
        contexto = abrir_navegador(pw, config, conta, pasta_dados)
        try:
            yield contexto.pages[0] if contexto.pages else contexto.new_page()
        finally:
            with contextlib.suppress(Exception):  # janela já fechada: o resultado do item não pode se perder por isso
                contexto.close()


def entrar(pagina, config, conta, pasta_dados, aguardar=perguntar, chamar=chamar_titular):
    """Confirma a conta sozinho. Só chama o titular se houver algo para ele resolver, com a janela ainda aberta."""
    from tela import Estudio, Parar
    estudio = Estudio(config, conta, pagina, pasta_dados)
    while True:
        try:
            pagina.goto(config["url_rascunhos"], wait_until="domcontentloaded")
            with contextlib.suppress(Exception):  # se nenhuma das duas telas aparecer, rascunhos() explica
                estudio.esperar(lambda: "/login" in pagina.url or estudio.todos("linha_rascunho").count(), estudio.tempos["tela"], "")
            if "/login" in pagina.url:
                chamar(f"O TikTok pediu login. Entre na conta {conta} na janela do navegador. Depois do login eu continuo sozinho.")
                try:
                    estudio.esperar(lambda: "/login" not in pagina.url, 900, "O login não foi feito em 15 minutos")
                finally:
                    chamar(None)
                estudio.pausa(2)
                continue
            print(f"Conta confirmada: {conta}. Rascunhos lidos: {len(estudio.rascunhos())}")
            return
        except Exception as erro:
            if pagina.is_closed():
                raise Parar("A janela do navegador foi fechada")
            motivo = str(erro).split("\nCall log")[0][:400]
            with contextlib.suppress(Exception):
                estudio.retrato("entrar")
            if aguardar(f"\nNão consegui confirmar a conta {conta}: {motivo}\n"
                        "Resolva na janela do navegador, que continua aberta. Depois: Enter = tentar de novo | P = parar: ").strip().upper() == "P":
                raise Parar(f"Conta {conta} não confirmada: {motivo}")


def main(argv=None):
    comeco = time.monotonic()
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

        with Trava(pasta_dados / "robo.lock"):
            plano = planejar(config, pasta_dados, a.arquivo, a.arquivo_sha256) if a.comando == "executar" else None
            conta = plano["conta"] if plano else a.conta
            if not plano:
                pedir_navegador(config["contas"][conta], conta)
            with aba_do_robo(config, conta, pasta_dados) as pagina:
                if not plano:
                    entrar(pagina, config, conta, pasta_dados)
                    return 0
                limpar_antigos(pasta_dados / "evidencias")
                estudio = Estudio(config, conta, pagina, pasta_dados)
                estudio.titular = TITULAR
                relatorio, saida = Execucao(config, plano, estudio,
                                            preparo.Diario(pasta_dados), pacote, comeco).executar()
        mostrar(relatorio)
        return saida
    except preparo.Recusa as recusa:
        mostrar(recusado(recusa))
        return 2 if recusa.parada else 1
    except Parar as erro:
        print(f"PARADO: {erro}", file=sys.stderr)
        return 2
    except Exception as erro:  # navegador que não abre, Drive fora do ar...: a fila precisa parar e saber por quê
        mostrar({"situacao": "ERRO", "motivos": [f"{type(erro).__name__}: {str(erro)[:600]}"], "parada_geral": True})
        return 2


if __name__ == "__main__":
    try:
        codigo = main()
    finally:
        desconectar()
    sys.exit(codigo)
