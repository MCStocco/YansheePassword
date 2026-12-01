"""Controle de acesso do Yanshee com suporte opcional a Expansion Board Rev. 1.0.

No proprio robo: python3 yanshee_acesso.py --placa [--oled ssd1306|sh1106]
Para conferir a placa sem mover o robo: python3 yanshee_acesso.py --testar-placa
"""

import argparse
from contextlib import closing
from datetime import datetime
from functools import partial
import getpass
import hashlib
import json
import os
import select
import shutil
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
import unicodedata

try:
    import YanAPI
except ImportError as erro:
    YanAPI = None
    ERRO_IMPORTACAO = str(erro)

ARQUIVO_SENHA = "senha_config.json"
PASTA_IMAGENS = "rostos_salvos"
MAX_TENTATIVAS = 3
BLOQUEIO_SEG = 15
PRAZO_RECONHECIMENTO = 10.0
PRAZO_VOZ = 4.0
PRAZO_HTTP = (3, 8)
LIMITE_QUADRO = 4 * 1024 * 1024

# Yanshee Expansion Board Rev. 1.0, numeracao BCM.
PINOS_RGB = (6, 13, 16)
PINOS_BOTOES = (5, 4)  # KEY1, KEY2
CORES_RGB = {
    "vermelho": (1, 0, 0),
    "verde": (0, 1, 0),
    "azul": (0, 0, 1),
    "amarelo": (1, 1, 0),
    "ciano": (0, 1, 1),
}
OPCOES_BOTOES = (("1", "2"), ("3", "4", "0"))
DEBOUNCE_SEG = 0.030
JANELA_CLIQUES_SEG = 0.45
POLL_BOTOES_SEG = 0.010
OLED_ENDERECO = 0x3C
OLED_LARGURA = 128
OLED_PAGINAS = 8

# Fonte 5 x 7. Cada byte descreve uma coluna, do topo (bit 0) para baixo.
FONTE_OLED = {
    " ": "0000000000", "?": "0201590906", ".": "0060600000",
    "-": "0808080808", "'": "0005030000", "/": "2010080402",
    ":": "0036360000", "_": "4040404040",
    "0": "3E5149453E", "1": "00427F4000", "2": "4261514946",
    "3": "2141454B31", "4": "1814127F10", "5": "2745454539",
    "6": "3C4A494930", "7": "0171090503", "8": "3649494936",
    "9": "064949291E", "A": "7E1111117E", "B": "7F49494936",
    "C": "3E41414122", "D": "7F4141221C", "E": "7F49494941",
    "F": "7F09090901", "G": "3E4149497A", "H": "7F0808087F",
    "I": "00417F4100", "J": "2040413F01", "K": "7F08142241",
    "L": "7F40404040", "M": "7F020C027F", "N": "7F0408107F",
    "O": "3E4141413E", "P": "7F09090906", "Q": "3E4151215E",
    "R": "7F09192946", "S": "4649494931", "T": "01017F0101",
    "U": "3F4040403F", "V": "1F2040201F", "W": "3F4038403F",
    "X": "6314081463", "Y": "0708700807", "Z": "6151494543",
}
FONTE_OLED = {letra: bytes.fromhex(colunas) for letra, colunas in FONTE_OLED.items()}
ACENTOS_OLED = {
    "\u0300": (0, 1, 2, 0, 0),  # grave
    "\u0301": (0, 0, 2, 1, 0),  # agudo
    "\u0302": (0, 2, 1, 2, 0),  # circunflexo
    "\u0303": (2, 1, 1, 2, 1),  # til
    "\u0308": (0, 1, 0, 1, 0),  # trema
    "\u0327": (0, 0, 512, 512, 0),  # cedilha, abaixo da letra
}
SEM_ACENTO_OLED = (0, 0, 0, 0, 0)

SERVOS_BRACOS = [
    "RightShoulderRoll",
    "RightShoulderFlex",
    "RightElbowFlex",
    "LeftShoulderRoll",
    "LeftShoulderFlex",
    "LeftElbowFlex",
]

# Posicao "braco para cima" (acesso confirmado)
ANGULOS_BRACOS_CIMA = {
    "RightShoulderRoll": 92,
    "RightShoulderFlex": 10,
    "RightElbowFlex": 81,
    "LeftShoulderRoll": 90,
    "LeftShoulderFlex": 166,
    "LeftElbowFlex": 99,
}

# Posicao dos bracos para frente / aberto (acesso negado - ajuste conforme "braco frente certo" do poses.json)
ANGULOS_BRACOS_FRENTE = {
    "RightShoulderRoll": 4,
    "RightShoulderFlex": 108,
    "RightElbowFlex": 95,
    "LeftShoulderRoll": 175,
    "LeftShoulderFlex": 79,
    "LeftElbowFlex": 78,
}


class Cliques:
    """Conta pressionamentos seguidos de soltura, com debounce nas duas bordas."""

    def __init__(self, pressionado, agora):
        self.lido = self.estavel = pressionado
        self.mudou_em = agora
        self.contar_ao_soltar = False
        self.total = 0
        self.prazo = None

    def atualizar(self, pressionado, agora):
        if pressionado != self.lido:
            self.lido = pressionado
            self.mudou_em = agora

        total = 0
        if self.prazo is not None and agora >= self.prazo:
            # Uma nova pressao iniciada dentro da janela ainda passa pelo debounce.
            if not self.lido or self.mudou_em >= self.prazo:
                total, self.total = self.total, 0
                self.prazo = None

        if self.lido != self.estavel and agora - self.mudou_em >= DEBOUNCE_SEG:
            self.estavel = self.lido
            if self.estavel:
                self.contar_ao_soltar = True
                self.prazo = None
            elif self.contar_ao_soltar:
                self.contar_ao_soltar = False
                self.total += 1
                self.prazo = agora + JANELA_CLIQUES_SEG
        return total


def _quadro_oled(textos):
    """Converte ate seis linhas de texto em paginas de pixels de 8 bits."""
    largura_texto = OLED_LARGURA // 6
    linhas = []
    for texto in textos:
        texto = unicodedata.normalize("NFC", texto.upper())
        linhas.extend(textwrap.wrap(texto, largura_texto) or [""])
    if len(linhas) > 6:
        linhas = linhas[:6]
        linhas[-1] = linhas[-1][:largura_texto - 3].rstrip() + "..."

    quadro = bytearray(OLED_LARGURA * OLED_PAGINAS)
    for numero, linha in enumerate(linhas):
        x = (OLED_LARGURA - len(linha) * 6) // 2
        pagina, deslocamento = divmod(numero * 10, 8)
        for caractere in linha:
            partes = unicodedata.normalize("NFD", caractere)
            colunas = FONTE_OLED.get(partes[0], FONTE_OLED["?"])
            acento = ACENTOS_OLED.get(partes[1:], SEM_ACENTO_OLED)
            for indice, (letra, marca) in enumerate(zip(colunas, acento)):
                pixels = ((letra << 2) | marca) << deslocamento
                quadro[pagina * OLED_LARGURA + x + indice] |= pixels & 0xFF
                quadro[(pagina + 1) * OLED_LARGURA + x + indice] |= pixels >> 8
            x += 6
    return quadro


class TelaOLED:
    def __init__(self, bus, modelo):
        self.bus = bus
        self.modelo = modelo
        self.quadro_anterior = None

    def _comandos(self, valores):
        for valor in valores:
            self.bus.write_byte_data(OLED_ENDERECO, 0x00, valor)

    def iniciar(self):
        # Sequencias do diagnostico da placa para 128 x 64 em modo de pagina.
        self._comandos((0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40))
        if self.modelo == "ssd1306":
            self._comandos((0x8D, 0x14, 0x20, 0x02))
            pre_carga = 0xF1
        else:
            self._comandos((0xAD, 0x8B))
            pre_carga = 0x22
        self._comandos((0xA1, 0xC8, 0xDA, 0x12, 0x81, 0xCF, 0xD9, pre_carga,
                        0xDB, 0x40, 0xA4, 0xA6, 0xAF))
        time.sleep(0.2)

    def mostrar(self, textos):
        quadro = _quadro_oled(textos)
        coluna = 2 if self.modelo == "sh1106" else 0
        for pagina in range(OLED_PAGINAS):
            inicio = pagina * OLED_LARGURA
            fim = inicio + OLED_LARGURA
            dados = quadro[inicio:fim]
            if self.quadro_anterior is not None and dados == self.quadro_anterior[inicio:fim]:
                continue
            self._comandos((0xB0 + pagina, coluna, 0x10))
            for posicao in range(0, OLED_LARGURA, 16):
                self.bus.write_i2c_block_data(
                    OLED_ENDERECO, 0x40, list(dados[posicao:posicao + 16]))
        self.quadro_anterior = quadro

    def close(self):
        try:
            self._comandos((0xAE,))
        finally:
            self.bus.close()


class PlacaExpansao:
    def __init__(self, modelo_oled):
        self.modelo_oled = modelo_oled
        self.gpio = None
        self.pinos_configurados = []
        self.rgb_disponivel = False
        self.botoes_disponiveis = False
        self.oled = None

    def iniciar(self):
        try:
            import RPi.GPIO as GPIO
            self.gpio = GPIO
            GPIO.setmode(GPIO.BCM)
            for pino in PINOS_RGB:
                GPIO.setup(pino, GPIO.OUT, initial=GPIO.LOW)
                self.pinos_configurados.append(pino)
            self.rgb_disponivel = True
            for pino in PINOS_BOTOES:
                GPIO.setup(pino, GPIO.IN, pull_up_down=GPIO.PUD_UP)
                self.pinos_configurados.append(pino)
            self.botoes_disponiveis = True
        except (ImportError, OSError, RuntimeError, ValueError) as erro:
            print("[AVISO EXPANSAO GPIO]:", erro, file=sys.stderr)

        try:
            from smbus2 import SMBus
            self.oled = TelaOLED(SMBus(1), self.modelo_oled)
            self.oled.iniciar()
        except (ImportError, OSError, RuntimeError) as erro:
            print("[AVISO EXPANSAO OLED]:", erro, file=sys.stderr)
            self._fechar_oled()

    def mostrar(self, cor, *textos):
        if self.rgb_disponivel:
            try:
                for pino, ativo in zip(PINOS_RGB, CORES_RGB[cor]):
                    self.gpio.output(pino, self.gpio.HIGH if ativo else self.gpio.LOW)
            except (OSError, RuntimeError, ValueError) as erro:
                self.rgb_disponivel = False
                print("[AVISO EXPANSAO RGB]:", erro, file=sys.stderr)
        if self.oled is not None:
            try:
                self.oled.mostrar(textos)
            except (OSError, RuntimeError) as erro:
                print("[AVISO EXPANSAO OLED]:", erro, file=sys.stderr)
                self._fechar_oled()

    def ler_botoes(self):
        if self.botoes_disponiveis:
            try:
                return tuple(self.gpio.input(pino) == self.gpio.LOW for pino in PINOS_BOTOES)
            except (OSError, RuntimeError, ValueError) as erro:
                self.botoes_disponiveis = False
                print("[AVISO EXPANSAO BOTOES]:", erro, file=sys.stderr)
        return None

    def _fechar_oled(self):
        if self.oled is not None:
            oled, self.oled = self.oled, None
            try:
                oled.close()
            except (OSError, RuntimeError) as erro:
                print("[AVISO EXPANSAO OLED]:", erro, file=sys.stderr)

    def close(self):
        pinos, self.pinos_configurados = self.pinos_configurados, []
        self.rgb_disponivel = self.botoes_disponiveis = False
        try:
            if pinos:
                try:
                    for pino in PINOS_RGB:
                        if pino in pinos:
                            self.gpio.output(pino, self.gpio.LOW)
                finally:
                    self.gpio.cleanup(pinos)
        except (OSError, RuntimeError, ValueError) as erro:
            print("[AVISO EXPANSAO GPIO]:", erro, file=sys.stderr)
        finally:
            self._fechar_oled()


def inicializar_api(robot_ip=None):
    import requests

    YanAPI.yan_api_init(robot_ip or "127.0.0.1")
    # Limita as chamadas deste SDK sem editar YanAPI.py nem alterar o modulo requests.
    YanAPI.requests = SimpleNamespace(
        get=partial(requests.get, timeout=PRAZO_HTTP),
        post=partial(requests.post, timeout=PRAZO_HTTP),
        put=partial(requests.put, timeout=PRAZO_HTTP),
        delete=partial(requests.delete, timeout=PRAZO_HTTP),
    )


def falar(texto, aguardar=False):
    """Aciona a sintese de voz (TTS) do Yanshee com protecao contra falhas."""
    try:
        timestamp = int(time.time())
        resposta = YanAPI.start_voice_tts(tts=texto, interrupt=True, timestamp=timestamp)
        _conferir_resposta("start_voice_tts", resposta)
        if aguardar:
            _aguardar_tarefa(
                "get_voice_tts_state",
                YanAPI.get_voice_tts_state,
                (timestamp,),
                timestamp,
                PRAZO_VOZ,
            )
    except Exception as e:
        print("[AVISO TTS]:", e)


def sinalizar_led_botao(cor, modo="breath", duracao=1.5):
    """Controla o LED do botao do peito via YanAPI."""
    try:
        YanAPI.set_robot_led(type="button", color=cor, mode=modo)
        if duracao > 0:
            time.sleep(duracao)
            YanAPI.set_robot_led(type="button", color=cor, mode="off")
    except Exception as e:
        print("[AVISO LED]:", e)


def ler_angulos_bracos():
    """Consulta e imprime os angulos atuais dos servos dos bracos."""
    try:
        resposta = YanAPI.get_servos_angles(SERVOS_BRACOS)
        print("[SERVO] get_servos_angles -> {}".format(resposta), flush=True)
        return resposta
    except Exception as e:
        print("[AVISO SERVO]:", e)
        return None


def mover_bracos_cima(runtime_ms=800):
    """Move os bracos para cima (acesso confirmado)."""
    try:
        resposta = YanAPI.set_servos_angles(ANGULOS_BRACOS_CIMA, runtime=runtime_ms)
        _conferir_resposta("set_servos_angles(bracos_cima)", resposta)
        time.sleep(max(runtime_ms / 1000.0, 0.2))
        ler_angulos_bracos()
    except Exception as e:
        print("[AVISO SERVO]:", e)


def mover_bracos_frente(runtime_ms=800):
    """Move os bracos para frente (acesso negado)."""
    try:
        resposta = YanAPI.set_servos_angles(ANGULOS_BRACOS_FRENTE, runtime=runtime_ms)
        _conferir_resposta("set_servos_angles(bracos_frente)", resposta)
        time.sleep(max(runtime_ms / 1000.0, 0.2))
        ler_angulos_bracos()
    except Exception as e:
        print("[AVISO SERVO]:", e)


def _nome_seguro(texto):
    """Sanitiza o nome para compor o nome do arquivo local."""
    limpo = "".join(c if (c.isalnum() or c in ("_", "-")) else "_" for c in texto.strip())
    return limpo or "usuario"


def _formatar_erro_api(resposta):
    """Extrai code, msg e resposta completa de um retorno da YanAPI."""
    if isinstance(resposta, dict):
        return "code={}, msg={}, raw={}".format(
            resposta.get("code"),
            resposta.get("msg"),
            resposta,
        )
    return "raw={}".format(resposta)


def _conferir_resposta(etapa, resposta):
    if not isinstance(resposta, dict) or resposta.get("code") not in (0, "0"):
        raise RuntimeError("{}: {}".format(etapa, _formatar_erro_api(resposta)))
    return resposta


def _aguardar_tarefa(etapa, obter, argumentos, timestamp, prazo):
    limite = time.monotonic() + prazo
    resposta = None
    while time.monotonic() < limite:
        resposta = _conferir_resposta(etapa, obter(*argumentos))
        if str(resposta.get("timestamp")) == str(timestamp) and resposta.get("status") == "idle":
            return resposta
        time.sleep(0.25)
    raise RuntimeError("{}: prazo de {}s excedido ({})".format(
        etapa, prazo, _formatar_erro_api(resposta)))


def _ler_quadro_mjpeg(resposta):
    resposta.raise_for_status()
    inicio_jpeg = b"\xff\xd8\xff"
    fim_jpeg = b"\xff\xd9"
    limite = time.monotonic() + PRAZO_HTTP[1]
    buffer = bytearray()
    inicio_encontrado = False
    for bloco in resposta.iter_content(chunk_size=4096):
        if not bloco:
            if time.monotonic() >= limite:
                break
            continue
        buffer.extend(bloco)
        if not inicio_encontrado:
            inicio = buffer.find(inicio_jpeg)
            if inicio < 0:
                del buffer[:-2]
                if time.monotonic() >= limite:
                    break
                continue
            del buffer[:inicio]
            inicio_encontrado = True
        fim = buffer.find(fim_jpeg, 3)
        if 0 < fim and fim + 2 <= LIMITE_QUADRO:
            return bytes(buffer[:fim + 2])
        if len(buffer) > LIMITE_QUADRO or time.monotonic() >= limite:
            break
    raise RuntimeError("O stream MJPEG nao retornou um quadro JPEG completo dentro do limite.")


def _capturar_foto_stream(pasta_temporaria, resolucao):
    """Captura um quadro JPEG diretamente do stream MJPEG sem usar /tmp nem take_vision_photo."""
    print("[CAMERA] open_vision_stream ({})".format(resolucao), flush=True)
    _conferir_resposta("open_vision_stream", YanAPI.open_vision_stream(resolution=resolucao))
    try:
        url = "http://{}:8000/stream.mjpg".format(YanAPI.ip)
        print("[CAMERA] Lendo quadro de {}".format(url), flush=True)
        time.sleep(0.5)
        with closing(YanAPI.requests.get(url=url, stream=True)) as resposta:
            quadro = _ler_quadro_mjpeg(resposta)
        nome_arquivo = "stream_{:%Y%m%d_%H%M%S_%f}.jpg".format(datetime.now())
        caminho = os.path.join(pasta_temporaria, nome_arquivo)
        with open(caminho, "wb") as arquivo:
            arquivo.write(quadro)
        return caminho, ".jpg"
    finally:
        try:
            _conferir_resposta("close_vision_stream", YanAPI.close_vision_stream())
        except Exception as erro:
            print("[AVISO CAMERA]:", erro)


def _processar_foto(nome, resolucao, cadastrar):
    os.makedirs(PASTA_IMAGENS, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PASTA_IMAGENS) as pasta_temporaria:
        amostra, extensao = _capturar_foto_stream(pasta_temporaria, resolucao)
        nome_local = "{}_{:%Y%m%d_%H%M%S_%f}{}".format(_nome_seguro(nome), datetime.now(), extensao)
        caminho_local = os.path.abspath(os.path.join(PASTA_IMAGENS, nome_local))
        if cadastrar:
            shutil.copyfile(amostra, caminho_local)
            print("[CAMERA] Imagem salva em: {}".format(caminho_local), flush=True)
            print("[CADASTRO] upload_vision_photo_sample", flush=True)
            _conferir_resposta(
                "upload_vision_photo_sample",
                YanAPI.upload_vision_photo_sample(amostra),
            )
            print("[CADASTRO] set_vision_tag ({})".format(nome), flush=True)
            # A etiqueta precisa usar o mesmo nome de arquivo enviado no upload.
            _conferir_resposta(
                "set_vision_tag",
                YanAPI.set_vision_tag([os.path.basename(amostra)], nome),
            )
        else:
            os.replace(amostra, caminho_local)
            print("[CAMERA] Imagem salva em: {}".format(caminho_local), flush=True)
    return caminho_local


def cadastrar_rosto_yanapi(nome, resolucao="640x480"):
    """Captura uma imagem via stream MJPEG e registra a amostra no servico facial do robo."""
    print("Olhe para a camera para cadastrar o rosto.", flush=True)
    falar("Olhe para a camera para cadastrar o rosto")
    time.sleep(1.5)
    try:
        caminho_local = _processar_foto(nome, resolucao, cadastrar=True)
    except Exception as erro:
        sinalizar_led_botao("red", modo="blink", duracao=1.5)
        return False, "Falha no cadastro de rosto: {}".format(erro)

    sinalizar_led_botao("green", modo="breath", duracao=1.5)
    falar("Rosto de {} cadastrado".format(nome), aguardar=True)
    return True, "Rosto de '{}' cadastrado! Imagem salva em: {}".format(nome, caminho_local)


def _extrair_nome_rosto(resultado):
    """Extrai o nome do resultado da tarefa de reconhecimento."""
    if not isinstance(resultado, dict) or resultado.get("code") not in (0, "0"):
        return None

    data = resultado.get("data")
    if not isinstance(data, dict):
        return None
    for campo in ("recognition", "analysis"):
        valor = data.get(campo)
        nome = valor.get("name") if isinstance(valor, dict) else valor
        if isinstance(nome, str) and nome.strip() and nome.strip().lower() != "none":
            return nome.strip()

    return None


def reconhecer_rosto_yanapi():
    """
    Executa reconhecimento facial via YanAPI.
    Retorna (reconhecido: bool, nome: str or None, bruto: dict or None).
    """
    tipo = "recognition"
    timestamp = int(time.time())
    iniciada = False
    try:
        inicio = YanAPI.start_face_recognition(tipo, timestamp)
        _conferir_resposta("start_face_recognition", inicio)
        iniciada = True
        res = _aguardar_tarefa(
            "get_visual_task_result",
            YanAPI.get_visual_task_result,
            ("face", tipo),
            timestamp,
            PRAZO_RECONHECIMENTO,
        )
    except Exception as erro:
        return False, None, {"msg": str(erro)}
    finally:
        if iniciada:
            try:
                fim = YanAPI.stop_face_recognition(tipo, timestamp)
                _conferir_resposta("stop_face_recognition", fim)
            except Exception as erro:
                print("[AVISO CAMERA]:", erro)

    nome = _extrair_nome_rosto(res)
    if nome:
        return True, nome, res
    return False, None, res


# --- Seguranca da senha de 4 digitos ---

def _hash_senha(senha, salt_hex):
    salt = bytes.fromhex(salt_hex)
    return hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), salt, 100000).hex()


def _gravar_json_atomico(caminho, payload):
    pasta = os.path.dirname(os.path.abspath(caminho)) or "."
    with tempfile.NamedTemporaryFile("w", dir=pasta, encoding="utf-8", delete=False) as tmp:
        json.dump(payload, tmp, indent=2)
        tmp_nome = tmp.name
    os.replace(tmp_nome, caminho)


def salvar_senha(senha_4):
    if not (isinstance(senha_4, str) and senha_4.isdigit() and len(senha_4) == 4):
        return False, "A senha deve conter exatamente 4 digitos numericos."

    salt_hex = os.urandom(16).hex()
    dados = {
        "salt": salt_hex,
        "hash": _hash_senha(senha_4, salt_hex),
        "falhas": 0,
        "bloqueado_ate_mono": 0.0,
    }
    _gravar_json_atomico(ARQUIVO_SENHA, dados)
    return True, "Senha de 4 digitos salva com sucesso."


def verificar_senha(senha_lida):
    if not isinstance(senha_lida, str):
        return False, "Senha invalida."
    if not os.path.exists(ARQUIVO_SENHA):
        return False, "Nenhuma senha cadastrada."

    with open(ARQUIVO_SENHA, "r", encoding="utf-8") as f:
        dados = json.load(f)

    agora = time.monotonic()
    bloqueado_ate = float(dados.get("bloqueado_ate_mono", 0.0))
    if agora < bloqueado_ate:
        restante = int(round(bloqueado_ate - agora))
        return False, "Bloqueado temporariamente. Aguarde {}s.".format(restante)

    if _hash_senha(senha_lida, dados["salt"]) == dados["hash"]:
        dados["falhas"] = 0
        dados["bloqueado_ate_mono"] = 0.0
        _gravar_json_atomico(ARQUIVO_SENHA, dados)
        return True, "Senha correta. Acesso liberado."

    falhas = int(dados.get("falhas", 0)) + 1
    if falhas >= MAX_TENTATIVAS:
        dados["falhas"] = 0
        dados["bloqueado_ate_mono"] = agora + BLOQUEIO_SEG
        msg = "Limite de tentativas atingido. Bloqueado por {}s.".format(BLOQUEIO_SEG)
    else:
        dados["falhas"] = falhas
        msg = "Senha incorreta. Tentativas restantes: {}.".format(MAX_TENTATIVAS - falhas)

    _gravar_json_atomico(ARQUIVO_SENHA, dados)
    return False, msg


def _ler_senha_segura(prompt="Digite a senha de 4 digitos: "):
    try:
        return getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print("\n[AVISO] Entrada de senha cancelada.")
        return None


def autenticar(placa=None):
    if placa is not None:
        placa.mostrar("azul", "VERIFICANDO ROSTO")
    sinalizar_led_botao("blue", modo="breath", duracao=0)
    falar("Verificando rosto", aguardar=True)

    ok_rosto, nome, bruto = reconhecer_rosto_yanapi()
    if ok_rosto:
        if placa is not None:
            placa.mostrar("verde", "ACESSO LIBERADO", nome)
        mover_bracos_cima(runtime_ms=800)
        falar("Acesso liberado para {}".format(nome), aguardar=True)
        sinalizar_led_botao("green", modo="breath", duracao=1.5)
        print("[OK] Rosto reconhecido: {}".format(nome))
        return True

    if placa is not None:
        placa.mostrar("vermelho", "ACESSO NEGADO", "ROSTO NAO RECONHECIDO")
    print("[NEGADO] Rosto nao detectado ou nao reconhecido ({}).".format(
        _formatar_erro_api(bruto)
    ))
    mover_bracos_frente(runtime_ms=800)
    falar("Acesso negado", aguardar=True)
    sinalizar_led_botao("red", modo="blink", duracao=1.5)
    return False


def _ler_cliques(placa, leitores):
    estados = placa.ler_botoes()
    if estados is None:
        return None
    agora = time.monotonic()
    if not leitores:
        leitores.extend(Cliques(estado, agora) for estado in estados)
        return (0, 0)
    return tuple(leitor.atualizar(estado, agora) for leitor, estado in zip(leitores, estados))


def _ler_opcao(placa):
    if placa is None or not placa.botoes_disponiveis or not sys.stdin.isatty():
        return input("Escolha: ").strip()

    from termios import TCIFLUSH, tcflush

    leitores = []
    if _ler_cliques(placa, leitores) is None:
        return input("Escolha: ").strip()
    print("Escolha: ", end="", flush=True)
    while True:
        pronto, _, _ = select.select([sys.stdin], [], [], POLL_BOTOES_SEG)
        if pronto:
            return input().strip()
        contagens = _ler_cliques(placa, leitores)
        if contagens is None:
            return input().strip()
        for indice, total in enumerate(contagens):
            comandos = OPCOES_BOTOES[indice]
            if 0 < total <= len(comandos):
                # Descarta a linha incompleta do menu antes de qualquer novo prompt.
                tcflush(sys.stdin.fileno(), TCIFLUSH)
                opcao = comandos[total - 1]
                print("{} [KEY{}: {} clique(s)]".format(opcao, indice + 1, total), flush=True)
                return opcao
        if any(contagens):
            print("\nSequencia de cliques sem comando.\nEscolha: ", end="", flush=True)


def menu(resolucao="640x480", placa=None):
    while True:
        if placa is not None:
            placa.mostrar("ciano", "YANSHEE", "AGUARDANDO COMANDO")
        print("\n=== YANSHEE - RECONHECIMENTO FACIAL + SENHA ===")
        print("1 - Autenticar (Rosto)")
        print("2 - Gravar / cadastrar rosto")
        print("3 - Cadastrar / alterar senha (4 digitos)")
        print("4 - Ler angulos atuais dos bracos")
        print("0 - Sair")
        if placa is not None and placa.botoes_disponiveis and sys.stdin.isatty():
            print("KEY1: 1 clique = opcao 1, 2 cliques = opcao 2")
            print("KEY2: 1 clique = opcao 3, 2 cliques = opcao 4, 3 cliques = opcao 0")
        try:
            opc = _ler_opcao(placa)
        except (EOFError, KeyboardInterrupt):
            print("\nSaindo...")
            break

        if opc == "1":
            autenticar(placa)
        elif opc == "2":
            if placa is not None:
                placa.mostrar("amarelo", "CADASTRAR ROSTO", "NOME NO TERMINAL")
            try:
                nome = input("Nome para gravar o rosto: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nOperacao cancelada.")
                continue
            if nome:
                if placa is not None:
                    placa.mostrar("amarelo", "CADASTRANDO ROSTO", "OLHE PARA A CAMERA")
                ok, msg = cadastrar_rosto_yanapi(nome, resolucao)
                print(msg)
            else:
                print("Nome invalido.")
        elif opc == "3":
            if placa is not None:
                placa.mostrar("amarelo", "CADASTRAR SENHA", "DIGITE NO TERMINAL")
            s = _ler_senha_segura("Nova senha (4 digitos): ")
            if s is not None:
                ok, msg = salvar_senha(s)
                print(msg)
        elif opc == "4":
            if placa is not None:
                placa.mostrar("amarelo", "LENDO ANGULOS")
            ler_angulos_bracos()
        elif opc == "0":
            break
        else:
            print("Opcao invalida.")


def testar_placa(placa):
    if placa.rgb_disponivel or placa.oled is not None:
        for cor in ("vermelho", "verde", "azul"):
            print("Confira o RGB e o OLED. Cor esperada: {}.".format(cor), flush=True)
            placa.mostrar(cor, "TESTE DA EXPANSAO", cor)
            time.sleep(0.8)

    leitores = []
    if _ler_cliques(placa, leitores) is None:
        print("[DIAGNOSTICO] Botoes indisponiveis.", file=sys.stderr)
        return 1

    print("Pressione e solte KEY1 e KEY2, um de cada vez. Prazo de 15 segundos.", flush=True)
    placa.mostrar("ciano", "TESTE DOS BOTOES", "PRESSIONE KEY1 E KEY2")
    limite = time.monotonic() + 15.0
    detectados = set()
    while time.monotonic() < limite and len(detectados) < len(PINOS_BOTOES):
        contagens = _ler_cliques(placa, leitores)
        if contagens is None:
            break
        for indice, total in enumerate(contagens, 1):
            if total:
                detectados.add(indice)
                print("KEY{}: {} clique(s).".format(indice, total), flush=True)
        time.sleep(POLL_BOTOES_SEG)

    if len(detectados) == len(PINOS_BOTOES) and placa.rgb_disponivel and placa.oled is not None:
        print("Ambos os botoes responderam. Confira o resultado visual do RGB e do OLED.")
        return 0
    print("[DIAGNOSTICO] Teste incompleto. Verifique os avisos e os botoes.", file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser(description="Reconhecimento facial e senha no Yanshee")
    parser.add_argument("--ip", default="127.0.0.1", help="IP do robo (padrao: 127.0.0.1)")
    parser.add_argument("--resolucao", default="640x480", help="Resolucao da foto (padrao: 640x480)")
    parser.add_argument("--placa", action="store_true", help="Ativa a Expansion Board no proprio Yanshee")
    parser.add_argument("--oled", choices=("ssd1306", "sh1106"), default="ssd1306",
                        help="Controlador OLED ao usar a placa (padrao: ssd1306)")
    diagnosticos = parser.add_mutually_exclusive_group()
    diagnosticos.add_argument("--testar-camera", action="store_true",
                              help="Tira e salva uma foto de teste via stream")
    diagnosticos.add_argument("--testar-placa", action="store_true",
                              help="Testa RGB, OLED e botoes sem chamar a YanAPI")
    args = parser.parse_args()

    if args.testar_placa:
        with closing(PlacaExpansao(args.oled)) as placa:
            placa.iniciar()
            try:
                return testar_placa(placa)
            except KeyboardInterrupt:
                return 130

    if YanAPI is None:
        print("[ERRO] Falha ao importar YanAPI: {}".format(ERRO_IMPORTACAO), file=sys.stderr)
        return 1

    inicializar_api(args.ip)
    if args.testar_camera:
        print("[DIAGNOSTICO] Python {} | {}".format(sys.version.split()[0], YanAPI.basic_url), flush=True)
        print("[DIAGNOSTICO] YanAPI: {}".format(YanAPI.__file__), flush=True)
        print("[DIAGNOSTICO] get_robot_battery_info", flush=True)
        try:
            _conferir_resposta("get_robot_battery_info", YanAPI.get_robot_battery_info())
        except Exception as erro:
            print("[AVISO] Falha na consulta da bateria: {}".format(erro), flush=True)
        try:
            _processar_foto("teste_camera", args.resolucao, cadastrar=False)
        except Exception as erro:
            print("[ERRO CAMERA] {}".format(erro), file=sys.stderr)
            return 1
    elif args.placa:
        with closing(PlacaExpansao(args.oled)) as placa:
            placa.iniciar()
            menu(args.resolucao, placa)
    else:
        menu(args.resolucao)
    return 0


if __name__ == "__main__":
    sys.exit(main())
