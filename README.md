# Monitor local de atividades

## Arquivos

- `monitor.py`: monitora mudanças de janela em foco, inatividade e grava os
  períodos ativos no SQLite.
- `interface.py`: interface gráfica para iniciar/parar o monitor, alterar as
  configurações, gerar o resumo do dia e documentar processos com anotações por
  etapa.
- `documentacao.py`: armazena sessões e etapas no SQLite e exporta rascunhos
  Markdown para a pasta `manuais`.
- `gerar_resumo.py`: gera `resumo_diario.md` a partir de `atividades.db`.
- `config.example.json`: modelo seguro de configuração; crie sua cópia local
  como `config.json`.
- `requirements.txt`: dependências do monitor sem OCR.
- `requirements-ocr.txt`: dependências adicionais para ativar OCR.

O monitor não faz requisições de rede. Os arquivos `atividades.db`, `monitor.log`
e `resumo_diario.md` ficam nesta pasta. Títulos e nomes de processos são dados
potencialmente sensíveis: ajuste as listas de bloqueio e proteja a pasta.

O OCR vem desativado. Quando ativado, o texto extraído da tela principal é
gravado no banco local, mas a imagem não é salva. A captura pode conter texto
visível de outras janelas; use o OCR somente se isso for aceitável. O pacote
`rapidocr-onnxruntime` requer Python até 3.12; o monitor sem OCR pode usar uma
versão mais recente do Python.

## Instalação e execução

No PowerShell, na pasta do projeto, crie o ambiente Python 3.12 e instale as
dependências:

```powershell
py -3.12 -m venv .venv312
.\.venv312\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .\config.example.json .\config.json
```

Abra a interface gráfica com:

```powershell
python .\interface.py
```

Ou clique duas vezes em `iniciar_interface.bat` para abrir a interface usando
automaticamente o ambiente Python 3.12 `.venv312`, sem janela de console.

No painel, acompanhe a janela atual, o tempo ativo do dia, os aplicativos e
títulos mais usados, os períodos recentes e sinais de alternância entre
aplicativos. A janela em andamento é contabilizada ao vivo e consolidada no
banco quando o foco muda ou o monitor é pausado. **Gerar resumo de hoje** cria
e abre `resumo_diario.md`; para incluir a janela em andamento, pause antes de
gerar. Os ajustes salvos passam a valer no próximo início.

Para ativar o OCR, use Python 3.12 ou anterior, instale também
`requirements-ocr.txt` no mesmo ambiente usado pela interface e altere
`"ativar_ocr"` para `true` em `config.json`:

```powershell
.\.venv312\Scripts\python.exe -m pip install -r requirements-ocr.txt
```

Se estiver usando Python 3.13 ou mais recente, deixe o OCR desativado ou
configure um ambiente Python 3.12 para instalá-lo.

Para iniciar o monitor sem abrir uma janela de console, encontre o caminho do
Python instalado com `py -0p` e use o `pythonw.exe` da mesma instalação:

```powershell
$pythonw = "C:\caminho\para\Python\pythonw.exe"
$projeto = "C:\caminho\para\este\projeto"
Start-Process -FilePath $pythonw `
  -ArgumentList "`"$projeto\monitor.py`"" `
  -WorkingDirectory $projeto
```

O processo fica em segundo plano até ser encerrado pelo Gerenciador de Tarefas
ou pelo sistema. Para iniciar automaticamente, cadastre esse comando no
Agendador de Tarefas do Windows para o logon do usuário.

Esse modo `pythonw.exe` é para executar o monitor sem janela. Para usar a GUI,
inicie `interface.py` com `python.exe`, pois a janela gráfica precisa aparecer.

## Documentar um processo

1. Inicie o monitor pela interface e abra a aba **Documentar processo**.
2. Informe um nome, inicie a documentação e escreva uma nota para cada etapa
   importante. A janela ativa é associada à nota, mas cliques e teclas não são
   capturados.
3. Use **Finalizar e criar manual**. O monitor será pausado para consolidar o
   último período, e o rascunho será salvo em `manuais\` e aberto localmente.

Se a interface for encerrada durante uma sessão, ela perguntará se você quer
retomá-la na próxima abertura. O OCR só será incluído no manual quando estiver
habilitado na configuração e a opção explícita **Incluir OCR no manual** for
marcada; revise qualquer conteúdo antes de compartilhar. O arquivo não é enviado
automaticamente para uma IA.
Se um período de janela atravessar o início ou o fim da sessão, o manual limita
o intervalo à sessão e identifica a duração proporcional como estimada; o OCR
desses períodos parciais não é incluído.

Após monitorar, gere o relatório de hoje, de uma data específica ou da semana:

```powershell
python .\gerar_resumo.py
python .\gerar_resumo.py 2026-12-17
python .\gerar_resumo.py semana
```

O formato legado `python .\gerar_resumo.py --data 2026-12-17` continua aceito.
O relatório ignora períodos menores que 5 segundos, agrupa os títulos do
`explorer.exe`, lista os 15 títulos mais usados e soma ida e volta nas 10
transições mais frequentes, ignorando `explorer.exe` e `pythonw.exe`.

Também detalha o uso em blocos de 30 minutos. Como o banco grava a duração total
entre mudanças de foco — não cada segundo ativo —, a distribuição dentro de
blocos é proporcional ao intervalo e identificada no relatório como estimativa.
Se ainda não houver `atividades.db`, o gerador cria um resumo vazio com um aviso.
