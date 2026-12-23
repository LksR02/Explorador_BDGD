# Explorador BDGD

Plugin para QGIS desenvolvido por **Lucas Aragão** para facilitar o acesso,
a compreensão e o uso das Bases de Dados Geográficas da Distribuidora
(BDGD), publicadas pela ANEEL. O objetivo é democratizar o uso desses dados
por profissionais do setor elétrico, pesquisadores, estudantes e demais
interessados.

## Instalação no QGIS

1. Baixe [bdgd_aneel_manager_0.23.0.zip](bdgd_aneel_manager_0.23.0.zip).
2. No QGIS, abra **Complementos → Gerenciar e Instalar Complementos →
   Instalar a partir de ZIP** e selecione o arquivo baixado.
3. Ative **Explorador BDGD** e abra o plugin pelo botão na barra de ferramentas
   ou pelo menu **Banco de dados → BDGD ANEEL**.
4. Para perguntar às bases com IA, use o botão **Assistente BDGD**, ao lado.

**Versão atual:** 0.23.0, experimental, validada com **QGIS 4.4.0**. As telas
também foram testadas com Qt 5.15, usado pelo QGIS 3, mas a última validação
completa no QGIS 3 é a da versão 0.21.0 (QGIS 3.44.6). Os metadados declaram
QGIS 3.28 a 4.99. O plugin usa NumPy, GDAL e Matplotlib do Python do QGIS.

O banco PostgreSQL local é opcional. Ele é instalado quando você escolhe
importar uma base ou abre **Meu PostgreSQL**, em **Windows de 64 bits**, com cerca de **480 MiB de download** e pelo menos **3 GiB livres**.
O QGIS continua disponível durante a preparação.

## Assistente BDGD: pergunte às bases

O assistente é um painel de conversa dentro do QGIS. Ele responde em português
**exclusivamente sobre as BDGDs que você tem** e mostra, em cada resposta, a
base e as tabelas usadas, o SQL e os dados calculados. Também desenha gráficos
e monta mapas explicados no QGIS.

1. Abra **Assistente BDGD**, vá ao catálogo da ANEEL e baixe a distribuidora e
   o ano.
2. Escolha como usar a base: importar para o PostgreSQL ou abrir localmente. A IA
   consulta **todas as suas bases ao mesmo tempo**, sem ativar nada. Uma base
   local ganha, na primeira consulta, um índice ao lado do arquivo, de tamanho
   semelhante ao dela.
3. Em **Conectar IA**, escolha quem responde e pergunte, por exemplo: *Quais
   são os dez municípios com maior consumo em baixa tensão?*

| IA | Como conectar | Cobrança |
|---|---|---|
| ChatGPT | Login com a sua conta | Seu plano ChatGPT |
| Claude, Gemini ou OpenAI | Chave de API | Por uso, no fornecedor |
| OpenRouter | Login com a sua conta | Créditos do OpenRouter |
| Ollama, LM Studio ou outro serviço compatível | Endereço do serviço | Nenhuma, se o modelo for local |

A Anthropic não permite que complementos usem o login do plano Claude. Quem
assina o Claude pode usá-lo pela conexão MCP, abaixo.

### Mapas feitos pela conversa

Peça, por exemplo: *Quero ver a rede elétrica de Goiás de forma didática, com
geração, subestações e grandes consumidores.* O assistente monta o mapa por
partes e você pede ajustes na mesma conversa:

- **Camadas** de uma consulta, de uma tabela inteira ou de elementos localizados
  pelo código. Redes com milhões de trechos são resumidas no banco antes de ir
  ao mapa.
- **Aparência** por categorias, faixas de valor, regras, tamanho proporcional,
  mapa de calor ou agrupamento, com ícones do setor elétrico, rótulos e fundo.
- **Explicação na tela:** título, legenda, fonte e um roteiro em cenas, que você
  percorre com as setas do cartão.
- **Arquivo:** PDF ou imagem, com uma página por cena. O layout também fica no
  projeto do QGIS, para você continuar editando.

As camadas são arquivos GeoPackage guardados em `_mapas`, na pasta das bases. A IA
só remove camadas que ela criou. Se você pedir, também muda a aparência das que já
estavam no projeto e guarda o estilo anterior.

O fundo claro padrão é o da Esri, sem cadastro. O CARTO passou a exigir uma
chave, gratuita para uso não comercial; se você tiver uma, informe-a em
**Conectar IA → Mapa base**. Se o serviço não responder, o mapa sai sem fundo e a
IA avisa.

### Nível de esforço

Em **Esforço**, ao lado do campo de pergunta, você escolhe quanto o modelo pensa
antes de responder. Mais esforço ajuda em mapas e análises complexos, mas demora
e gasta mais. A troca vale já para a próxima etapa, mesmo no meio de uma resposta.
A mesma opção está em **Conectar IA**. Só aparecem os níveis que o modelo aceita.

### Usar no Claude, no Codex e em outros programas (MCP)

O plugin tem um servidor [MCP](https://modelcontextprotocol.io) próprio. No menu
**…** do painel, abra **Usar em outra IA (MCP)**, ative o acesso e copie a
configuração do seu programa: Claude Code, Claude Desktop, Codex, VS Code e
outros compatíveis. O QGIS precisa estar aberto. O servidor vem desativado,
atende somente este computador, exige uma chave e permite as mesmas consultas e
camadas de mapa do chat, sem acesso a outros arquivos.

### Segurança, privacidade e limites

- **Consultas só leem.** Cada consulta é conferida antes de executar e roda em uma
  conexão que não permite alterar as bases nem ler outros arquivos ou tabelas.
- **A IA não altera dados.** Cada base importada é uma cópia única, protegida no
  próprio banco contra mudanças.
- **O que sai do computador.** Sua pergunta, a descrição das tabelas consultadas,
  com exemplos de valores, e até 100 linhas de cada resultado vão para a IA
  escolhida. Ao montar um mapa, vai também uma imagem da área do mapa, com o que
  estiver visível nela, para a IA conferir o resultado. A base não é enviada. Com
  um modelo local, nada sai.
- **O que fica no computador.** Conversas e credenciais ficam na sua conta (no
  Windows, em `%LOCALAPPDATA%/ExploradorBDGD`, com as credenciais cifradas pelo
  sistema) e nunca vão para os projetos do QGIS. As camadas criadas no mapa
  guardam a consulta que as gerou.
- **Duas fontes.** Uma consulta reúne quantas bases do PostgreSQL quiser, ou até
  dez bases locais. Bases das duas fontes são consultadas separadamente, e a IA
  junta os resultados.
- **Ano conferido.** Há bases publicadas com dados de outro ano. O plugin compara
  o ano com o período declarado dentro da base e avisa você e a IA.
- **IA erra.** Confira o SQL e os dados antes de usar um número. DIC e FIC são
  individuais e não substituem DEC e FEC, e uma unidade pode ter mais de uma
  linha no ano.

## O que a ferramenta oferece

- Preparo e início automáticos de PostgreSQL/PostGIS, com conexão pronta no QGIS.
- Organização das bases por distribuidora e ano e reconhecimento das camadas.
- Nomes e descrições acessíveis para entidades e campos, preservando os códigos oficiais.
- Perfis de carregamento para rede, consumidores, geração e visão geral.
- Consulta e carregamento de camadas das bases já importadas no PostgreSQL.
- Lista oficial das publicações da ANEEL e download das geodatabases.
- Assistente que responde perguntas sobre as bases com a IA que você já usa.
- Mapas montados pela conversa, com legenda, roteiro em cenas e PDF.
- Servidor MCP para consultar as bases a partir de outros programas de IA.
- Análises descritivas de consumo, amostragem configurável, indicadores,
  gráficos, filtros e exportação de resultados com metadados de execução.

## Primeiro uso dos dados

O plugin prepara a infraestrutura do banco; **uma instalação nova começa
sem bases importadas**. O usuário escolhe as distribuidoras e os anos que
pretende estudar. Depois de cada download, o plugin pergunta como usar a base:

- **PostgreSQL com PostGIS:** copia a base para o banco (`chesp_2025`), protegida
  contra mudanças. Mapas por tema, análises e perguntas à IA usam essa cópia.
  Importar de novo a atualiza.
- **Local:** abre a geodatabase baixada, somente leitura, sem usar o banco.

A versão 0.22.0 criava também uma cópia `_dev` de cada base. Ela não é mais usada:
**Apagar cópias dev**, em **Meu PostgreSQL**, mostra quanto ocupam e libera o
espaço depois da sua confirmação.

Para importar, tenha livre no disco o dobro do tamanho da geodatabase mais 2 GiB. Para usar
outro disco, abra **Opções avançadas de armazenamento** no catálogo: a **Pasta
das bases** vale para os downloads, e **Mover para outra unidade** leva o banco
inteiro. O banco é copiado, conferido arquivo por arquivo e ligado no novo
lugar antes da troca; a cópia antiga só é apagada se você pedir. O destino
precisa ser uma unidade interna em NTFS. O
campo `CMAX` da tabela SEGCON aparece como `cmax_`, porque o PostgreSQL reserva
esse nome.

O **Catálogo BDGD** lê a lista de publicações na conta oficial da
agência no ArcGIS. Selecione a distribuidora e os anos e utilize as ações de
download da interface. Quem preferir pode informar, nas opções avançadas, um
catálogo CSV próprio com os campos `id`, `type`, `title`, `tags` e `modified`.

Na origem PostgreSQL, as bases disponíveis são reconhecidas por schemas
no padrão `distribuidora_AAAA`. Selecione a distribuidora, os anos e as
camadas para adicioná-las ao mapa ou definir uma análise. Bases já presentes
na instalação portátil administrada pelo projeto podem ser reutilizadas.

O banco gerenciado fica em `%LOCALAPPDATA%/ExploradorBDGD/postgres`, fora da
pasta do plugin, atende em `127.0.0.1` e é reutilizado nas próximas aberturas.
Credenciais são geradas localmente; a conexão salva no QGIS não contém senha.
QGIS e GDAL utilizam o arquivo libpq de credenciais da conta Windows. Os
detalhes técnicos e o histórico estão no
[README do plugin](plugins/bdgd_aneel_manager/README.md).

## Desenvolvimento e validação

O código do complemento está em `plugins/bdgd_aneel_manager/`.
Para gerar o ZIP, execute `scripts/package_plugin.py` com Python.
Para executar os testes, utilize o Python distribuído com seu QGIS:

```powershell
& '<OSGeo4W>/bin/python-qgis.bat' scripts/test_plugin.py
```

A versão 0.23.0 passou por **242 testes automatizados** no QGIS 4.4.0. O que
foi e o que não foi verificado está em
[VALIDATION.md](plugins/bdgd_aneel_manager/VALIDATION.md). O teste de
integração do banco usa os ZIPs oficiais em `logs/bootstrap_downloads/`; essas
dependências e os bancos de teste não acompanham o repositório.

## Contribuições e licença

Relate problemas e sugestões em
[Issues](https://github.com/LksR02/Explorador_BDGD/issues).
Contribuições que reduzam barreiras de uso, melhorem a documentação ou ampliem
a compatibilidade são bem-vindas.

Copyright © 2026 Lucas Aragão. O código deste projeto é distribuído sob
**GNU General Public License v3.0 (GPL-3.0-only)**, conforme [LICENSE](LICENSE).
Os dados da ANEEL e os componentes de terceiros mantêm seus próprios termos
de uso e licenças. Este projeto é independente e não representa uma
ferramenta oficial da ANEEL ou do QGIS.

