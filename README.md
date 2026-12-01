# Controle de acesso do Yanshee

O [script `yanshee_acesso.py`](yanshee_acesso.py) usa a câmera do Yanshee para reconhecer rostos cadastrados. A Expansion Board Rev. 1.0 acrescenta um LED RGB, um OLED com o resultado do acesso e dois botões que acionam as opções do menu. O robô continua anunciando o resultado por voz e sinalizando com o LED do peito e os braços.

## Preparar o robô

Para usar a placa, execute o script no Raspberry Pi interno do Yanshee, com a Expansion Board conectada e o barramento I²C habilitado (`/dev/i2c-1`). Use o ambiente Python do robô, com `YanAPI` e `requests` disponíveis para o menu e a câmera.

Se faltarem as dependências da placa, instale-as no Yanshee.

```bash
sudo apt install python3-rpi.gpio
python3 -m pip install --user 'smbus2==0.6.1'
```

A revisão 1.0 usa os GPIOs BCM 6, 13 e 16 para vermelho, verde e azul, respectivamente. KEY1 usa BCM 5 e KEY2 usa BCM 4. O OLED de 128 × 64 pixels usa o endereço `0x3C` no barramento I²C 1. [Guia da Expansion Board Rev. 1.0](https://github.com/TecnoBridge-Robotics/yanshee_expansion_board#readme)

## Testar a placa e abrir o menu

Abra um terminal interativo na pasta em que salvou o script. O diagnóstico da placa pode ser executado sem acionar a câmera ou os braços.

```bash
python3 yanshee_acesso.py --testar-placa
```

Confira as três cores do RGB e o texto no OLED. Quando o terminal pedir, pressione e solte KEY1 e KEY2, um de cada vez. O diagnóstico tem até 15 segundos para registrar os dois botões.

Inicie o menu com a opção `--placa` para usar o teclado e os botões.

```bash
python3 yanshee_acesso.py --placa
```

O controlador OLED padrão é o SSD1306. Se o módulo usar SH1106, acrescente `--oled sh1106` tanto ao diagnóstico quanto à abertura do menu. Para usar apenas o teclado, execute `python3 yanshee_acesso.py`.

## Comandos

| Tecla do menu | Botão da placa | Ação |
| --- | --- | --- |
| `1` | KEY1, 1 clique | Autenticar por reconhecimento facial |
| `2` | KEY1, 2 cliques | Capturar a foto e cadastrar o rosto |
| `3` | KEY2, 1 clique | Cadastrar ou alterar o PIN de quatro dígitos |
| `4` | KEY2, 2 cliques | Consultar os ângulos dos braços |
| `0` | KEY2, 3 cliques | Sair |

Faça os cliques consecutivos no mesmo botão, com até cerca de 0,45 segundo entre eles. O comando é executado após a última soltura e o fim dessa janela. Para cadastrar um rosto ou um PIN, digite o nome ou o PIN no terminal quando solicitado. O PIN fica oculto durante a digitação. A opção de autenticação do menu usa o rosto cadastrado.

## Status da placa

| Cor | Significado | OLED |
| --- | --- | --- |
| Ciano | Espera | Aguardando comando |
| Azul | Reconhecimento em andamento | Verificando rosto |
| Verde | Acesso liberado | Acesso liberado e nome da pessoa |
| Vermelho | Acesso negado | Acesso negado e rosto não reconhecido |
| Amarelo | Outra opção em andamento | Cadastro de rosto ou PIN, ou leitura dos ângulos |

## Câmera e arquivos locais

Use o modo de diagnóstico da câmera para tirar e salvar uma foto de teste pelo fluxo de vídeo do robô.

```bash
python3 yanshee_acesso.py --testar-camera
```

Use `--resolucao` para escolher outra resolução de captura. O padrão é `640x480`. Use `--ip` para selecionar o IP atendido pela YanAPI. O padrão é `127.0.0.1`, e a Expansion Board é sempre acessada no equipamento que executa o script. A lista de opções está em `python3 yanshee_acesso.py --help`.

O script grava as fotos em `rostos_salvos/` e o hash do PIN em `senha_config.json`, ambos relativos à pasta de onde é executado. Para continuar usando os arquivos existentes, inicie o script na mesma pasta usada anteriormente.

## Validação

Passaram 16 testes automatizados e um teste em terminal com teclado e os cinco comandos por botão simulados. A sintaxe foi conferida para Python 3.5. A validação física do RGB, do OLED, dos botões, da câmera e dos servos deve ser feita no Yanshee.
