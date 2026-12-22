# JARVIS — assistente de PC, offline e grátis (Windows 10/11)

Você fala (ou digita) e o JARVIS faz: abre programas, organiza arquivos, mexe nas janelas, digita,
controla o volume, mostra a bateria, cria temporizadores e mais. Tudo roda **no seu computador**:
sem contas, sem chaves de API e sem mensalidade. A internet só é usada na instalação e quando você
pede para abrir um site ou pesquisar.

| Parte | O que usa |
|---|---|
| Cérebro (entende o pedido) | [Ollama](https://ollama.com) com `qwen3.5:4b` (8 GB de RAM) ou `qwen3.5:9b` (16 GB+) |
| Ouvir | faster-whisper em português: `base` (espera "Jarvis" e ouve "sim/não") e `small` (transcreve o pedido) |
| Falar | Piper, voz masculina `pt_BR-faber-medium` |
| Tela | CustomTkinter (tema escuro) |

## O que você precisa

- Windows 10 ou 11 de **64 bits**
- **8 GB de RAM** (16 GB ou mais usa o modelo maior automaticamente)
- **~10 GB livres** no disco (cerca de 14 GB se tiver 16 GB de RAM, por causa do modelo maior)
- Internet na instalação (vários GB para baixar)
- Microfone e caixa de som (opcionais: o modo texto funciona sem eles)

## Instalação (passo a passo)

1. **Instale o Python 3.11 (64 bits).** Abra o *Prompt de Comando* e rode:
   ```
   winget install -e --id Python.Python.3.11
   ```
   Ou baixe em <https://www.python.org/downloads/release/python-3119/> (marque
   **"Add python.exe to PATH"**). Precisa ser a versão 3.11.
2. **Instale o Ollama:** <https://ollama.com/download/windows>. (Se você pular este passo, o
   instalador do JARVIS oferece instalar pelo `winget`.)
3. **Baixe o JARVIS** e extraia a pasta `jarvis` em um lugar simples, por exemplo
   `C:\Users\SeuNome\jarvis`. Não coloque dentro de *Arquivos de Programas*.
4. **Dê dois cliques em `setup.bat`** e espere. Ele cria o ambiente, instala as bibliotecas, baixa os
   modelos e confere tudo. Se parar, leia a mensagem de erro, corrija e rode de novo (o que já foi
   baixado não é baixado outra vez).
5. **Dê dois cliques em `run.bat`** para abrir o JARVIS.

> O Windows pode avisar que o arquivo veio da internet (SmartScreen): clique em *Mais informações* →
> *Executar assim mesmo*. Os `.bat` são texto puro: você pode abrir no Bloco de Notas e conferir.

## Como usar

- **Digitando:** escreva no campo de baixo e aperte Enter. Sempre funciona, mesmo sem microfone.
- **Falando:** diga **"Jarvis, …"** numa frase só ("Jarvis, abre o bloco de notas"), ou diga só
  "Jarvis", espere o *bipe* e fale.
- **F8** (ou o botão *Falar*): fala sem precisar dizer "Jarvis".
- **F12** (ou o botão *Parar*): **interrompe tudo** — tarefa, fala e perguntas. Os temporizadores já
  criados continuam (peça "cancela o temporizador").
- O microfone fica **mudo enquanto o JARVIS fala**. Espere ele terminar antes de responder por voz, ou
  use os botões **Sim/Não**.
- Para confirmar falando, responda curto: **"sim"**, **"pode"** ou **"confirmo"**. Um "sim" no meio de uma
  conversa não conta. **"não"** ou **"cancela"** sempre cancelam.

Só texto no terminal: `run.bat --text` (digite `sair` para encerrar).
Conferir a instalação: `run.bat --check`.

### Exemplos

- "abre o bloco de notas e escreve olá"
- "quanto de bateria?" · "como está a memória?"
- "apaga teste.txt" (ele pede confirmação)
- "cria um arquivo lista.txt com leite e pão" · "acrescenta café no lista.txt"
- "renomeia relatorio.txt para relatorio final" · "move foto.png para Imagens"
- "procura arquivos com orçamento no nome"
- "minimiza o Chrome" · "fecha o Spotify"
- "abre o youtube" · "pesquisa receita de pão de queijo"
- "aumenta o volume" · "coloca o volume em 30" · "tira um print"
- "me lembra em 10 minutos de tirar o bolo" · "bloqueia a tela"

**Velocidade:** ao abrir, o JARVIS carrega o modelo e lê as instruções (status *CARREGANDO*). Em um PC sem
placa de vídeo isso leva de um a dois minutos; dá para digitar antes, e o pedido é atendido assim que o
modelo estiver pronto. Depois,
a maioria dos pedidos leva de 3 a 20 segundos (medido numa máquina virtual de 4 núcleos, sem GPU).

## Segurança

O JARVIS **não executa comandos nem código** e **não abre terminais** (Prompt, PowerShell, WSL,
Python, Regedit, desinstaladores…). Essas regras estão no programa, não dependem do modelo.

**Pede confirmação antes de:**
- apagar, substituir um arquivo ou fechar programas/janelas;
- enviar algo (Enter em navegador/WhatsApp/e-mail, botões "Enviar", "Comprar", "Sim"…);
- atalhos que fecham ou salvam (Alt+F4, Ctrl+W, Ctrl+S);
- digitar em editores com terminal embutido (VS Code etc.) ou clicar em algo que ele não reconhece;
- **qualquer mudança** feita depois de ler um arquivo ou resultado da internet, no mesmo pedido.

**Outras proteções:**
- Apagar e substituir sempre mandam o arquivo antigo para a **Lixeira**. Se o Windows fosse apagar de
  vez (arquivo grande demais, pendrive, rede), ele recusa.
- Pastas do sistema (`Windows`, `Arquivos de Programas`, `ProgramData`, `AppData`), de outros usuários,
  `.ssh` e a própria pasta do JARVIS são bloqueadas.
- Não cria nem renomeia para programas/scripts (`.exe`, `.bat`, `.ps1`, `.lnk`…).
- Não digita em terminais, no Explorador de Arquivos, no menu Iniciar ou no Gerenciador de Tarefas.
- Texto de arquivos, sites e títulos de janelas é tratado como **informação, nunca como ordem**.
- Sem resposta à confirmação em 60 segundos = **não**.

**Registro:** tudo o que ele faz fica em `logs\jarvis.log` e no banco `data\memory.db` (tabela
`actions`). Esses arquivos ficam só no seu PC; apague-os quando quiser.

Um assistente que controla o PC pode errar: confira o que ele pergunta antes de responder "sim".

## Configuração (`config\settings.yaml`)

Abra no Bloco de Notas com o JARVIS fechado. Cada linha tem um comentário. Os mais úteis:

| Opção | Para quê |
|---|---|
| `llm.model` | `auto`, ou um modelo fixo como `qwen3.5:4b` |
| `voice.enabled` | `false` desliga microfone e fala |
| `voice.wake_enabled` | `false`: só F8 ou botão ativam o microfone |
| `voice.min_rms` | aumente se ruídos ativam o reconhecimento; diminua se o microfone é baixo |
| `llm.keep_alive` | quanto tempo o modelo fica na memória sem uso (é liberado ao fechar) |
| `voice.input_device` / `output_device` | escolher outro microfone ou alto-falante (número ou nome) |

## Problemas comuns

| Problema | O que fazer |
|---|---|
| "O Ollama não está em execução" | Abra o aplicativo **Ollama** (ícone perto do relógio) |
| "O modelo … não está instalado" | Rode o `setup.bat` de novo, ou `ollama pull qwen3.5:4b` |
| Muito lento ou "memória insuficiente" | Feche outros programas; use `model: qwen3.5:4b` |
| Erro ao carregar DLL (`ctranslate2`, `onnxruntime`) | `winget install -e --id Microsoft.VCRedist.2015+.x64` |
| Não ouve | Configurações → Privacidade e segurança → Microfone → permitir apps de área de trabalho |
| Não entende "Jarvis" | Use F8; ou mude `wake_model` para `small` (mais preciso, usa mais CPU) e rode o `setup.bat` |
| Responde quando ninguém chamou | Uma frase parecida com "Jarvis" (ex.: "já vi esse…") pode ativar; desligue com `wake_enabled: false` |
| Não digita em um programa aberto como administrador | O Windows bloqueia; abra o programa normalmente |
| Instalação quebrada | Apague a pasta `.venv` e rode o `setup.bat` de novo |

## O que foi testado

Automaticamente, num **Windows real do GitHub Actions** (Windows Server 2025, 4 núcleos, 16 GB, sem
placa de vídeo, com o `qwen3.5:4b`):

- o `setup.bat` do zero e o `--check`;
- os três exemplos principais: abrir o Bloco de Notas e escrever "olá", perguntar a bateria e apagar um
  arquivo (pergunta antes; o arquivo vai para a Lixeira);
- atalhos, acentos, clique por nome, minimizar/maximizar/restaurar, aviso de "salvar?", abrir, renomear,
  mover e procurar arquivos, abrir site, pesquisar, temporizador e recusa do PowerShell;
- voz sem microfone (o Piper fala e o Whisper escuta): reconheceu "Jarvis, …", e ruídos não confirmaram nada;
- a interface abrindo, aceitando digitação e respondendo.

**Ainda não testado (confira no seu PC):**

- microfone e alto-falante de verdade, com a sua voz e o barulho do ambiente;
- volume (o servidor de teste não tem placa de som), bloqueio de tela e as teclas físicas F8/F12;
- Windows 10/11 "de casa": o Bloco de Notas novo do Windows 11, Calculadora e apps da Microsoft Store,
  WhatsApp, Office;
- um PC com 8 GB de RAM, a leitura de bateria num notebook e o modelo `qwen3.5:9b`.

## Para desenvolvedores

```
jarvis/
  main.py            entrada (gráfico, --text, --check)
  core/              brain (laço de ferramentas, máx. 8 passos), safety, memory, llm, tools
  hands/             apps, files, windows, input, web, system
  voice/             listen (microfone + STT), speak (Piper), wakeword
  ui/app.py          painel CustomTkinter
  config/            settings.yaml
  tests/             testes (usam um Windows falso; rodam em qualquer sistema)
```

Testes: `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt` e depois
`.venv\Scripts\python.exe -m pytest`. O `tests\e2e_windows.py` testa de verdade (abre o Bloco de
Notas, cria e apaga um arquivo próprio) e é o que o GitHub Actions roda em
`.github/workflows/jarvis-windows.yml` — apague esse arquivo se não quiser os testes automáticos.

Licença de terceiros: o Piper (`piper-tts`) é GPL-3.0; confira as licenças dos modelos antes de
redistribuir.
