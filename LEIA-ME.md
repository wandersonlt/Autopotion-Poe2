# Auto Potion PoE2 — guia de manutenção

## Estrutura (onde mexer em cada coisa)

| Arquivo | Para que serve | Mexa aqui quando quiser... |
|---|---|---|
| `poe2ap/tema.json` | **O "CSS"**: cores, fontes, tamanhos, formato da HUD e dos avisos | mudar o visual |
| `poe2ap/textos.json` | **Todos os textos**: títulos, descrições, botões, avisos | mudar a escrita |
| `poe2ap/ui.py` | Janela principal e menus flutuantes | mudar o layout/os botões |
| `poe2ap/overlay.py` | HUD na barra de título do jogo + aviso "Ajustando... aguarde" | mudar a HUD |
| `poe2ap/bot.py` | O robô: lê a tela, se ajusta sozinho, aperta as poções | mudar o comportamento |
| `poe2ap/vision.py` | Leitura dos orbes, detecção automática, calibração por resolução | mudar o reconhecimento |
| `poe2ap/winapi.py` | Teclas, janelas do jogo, DPI (ctypes) | mexer no Windows |
| `poe2ap/tray.py` | Ícone na bandeja | — |
| `poe2ap/config.py` / `paths.py` | Configurações padrão / pastas, log, backups | mudar padrões |
| `poe2ap/version.py` | **Versão** (aumente a cada mudança) | sempre |
| `poe2_autopotion_gui.py` | Arquivo de ENTRADA: baixa/atualiza a pasta `poe2ap` e abre o programa | quase nunca |
| `launcher.py` + `build_exe.bat` | Geram o `.exe` | só para gerar um `.exe` novo |
| `gerar_manifest.py` / `manifest.json` | Lista de arquivos + hash usada na atualização | sempre antes de subir |

### Exemplos rápidos
- **Cor do dourado / do botão ligar:** `tema.json` → `cores` → `dourado`, `botao_ligar`...
- **Formato do texto da HUD:** `tema.json` → `hud` → `formato` (aceita `{status} {vida} {mana} {log}`).
- **Trocar um título ou descrição de menu:** `textos.json` → `menus` → (menu) → `titulo` / `descricao`.
- O programa **recarrega o tema sozinho** em poucos segundos quando o arquivo muda (ou use HUD e janelas > Recarregar tema).
- O usuário pode ter o próprio tema: `config\tema.json` na pasta do programa, só com as chaves que quiser mudar.

## Como publicar uma atualização (GitHub)

1. Edite os arquivos que quiser em `poe2ap\` e **aumente a versão** em `poe2ap\version.py`.
2. Rode `python gerar_manifest.py` (atualiza o `manifest.json`).
3. Suba **tudo junto** para a raiz do repositório (público): `poe2_autopotion_gui.py`, `manifest.json`, `gerar_manifest.py`, `launcher.py`, `build_exe.bat`, `LEIA-ME.md` e a pasta `poe2ap`.
4. Pronto: ao abrir, o programa de cada usuário compara o `manifest.json`, **pergunta se quer atualizar** e baixa **só os arquivos que mudaram**.

Segurança embutida: cada arquivo é conferido por hash e por sintaxe antes de ser trocado; se algo estiver errado, a atualização é recusada. Se a versão nova não abrir, o programa volta sozinho para a anterior (`poe2ap.prev`).

## Gerar o .exe (só uma vez, ou se mudar o launcher)

Com `launcher.py`, `poe2_autopotion_gui.py` e a pasta `poe2ap` juntos, dê duplo clique em `build_exe.bat`. O `.exe` sai em `dist\`. Ao abrir pela primeira vez ele cria a pasta `PoE2AutoPotion` ao lado dele (config, calibração por resolução, logs, backups).

## Rodar direto do código (desenvolvimento)

`python poe2_autopotion_gui.py` na pasta do repositório: roda os arquivos locais, **sem** baixar nada.
