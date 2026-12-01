import argparse
from contextlib import closing
from datetime import datetime
from functools import partial
import getpass
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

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


def autenticar():
    sinalizar_led_botao("blue", modo="breath", duracao=0)
    falar("Verificando rosto", aguardar=True)

    ok_rosto, nome, bruto = reconhecer_rosto_yanapi()
    if ok_rosto:
        mover_bracos_cima(runtime_ms=800)
        falar("Acesso liberado para {}".format(nome), aguardar=True)
        sinalizar_led_botao("green", modo="breath", duracao=1.5)
        print("[OK] Rosto reconhecido: {}".format(nome))
        return True

    print("[NEGADO] Rosto nao detectado ou nao reconhecido ({}).".format(
        _formatar_erro_api(bruto)
    ))
    mover_bracos_frente(runtime_ms=800)
    falar("Acesso negado", aguardar=True)
    sinalizar_led_botao("red", modo="blink", duracao=1.5)
    return False


def menu(resolucao="640x480"):
    while True:
        print("\n=== YANSHEE - RECONHECIMENTO FACIAL + SENHA ===")
        print("1 - Autenticar (Rosto)")
        print("2 - Gravar / cadastrar rosto")
        print("3 - Cadastrar / alterar senha (4 digitos)")
        print("4 - Ler angulos atuais dos bracos")
        print("0 - Sair")
        try:
            opc = input("Escolha: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nSaindo...")
            break

        if opc == "1":
            autenticar()
        elif opc == "2":
            try:
                nome = input("Nome para gravar o rosto: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nOperacao cancelada.")
                continue
            if nome:
                ok, msg = cadastrar_rosto_yanapi(nome, resolucao)
                print(msg)
            else:
                print("Nome invalido.")
        elif opc == "3":
            s = _ler_senha_segura("Nova senha (4 digitos): ")
            if s is not None:
                ok, msg = salvar_senha(s)
                print(msg)
        elif opc == "4":
            ler_angulos_bracos()
        elif opc == "0":
            break
        else:
            print("Opcao invalida.")


def main():
    parser = argparse.ArgumentParser(description="Reconhecimento facial e senha no Yanshee")
    parser.add_argument("--ip", default="127.0.0.1", help="IP do robo (padrao: 127.0.0.1)")
    parser.add_argument("--resolucao", default="640x480", help="Resolucao da foto (padrao: 640x480)")
    parser.add_argument("--testar-camera", action="store_true", help="Tira e salva uma foto de teste via stream")
    args = parser.parse_args()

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
    else:
        menu(args.resolucao)
    return 0


if __name__ == "__main__":
    sys.exit(main())
