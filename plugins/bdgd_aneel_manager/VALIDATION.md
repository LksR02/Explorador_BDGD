# Validação do Explorador BDGD

## Versão 0.22.0

197 testes automatizados passam no Python do QGIS 4.4.0 (Qt 6), no Windows. Eles
usam bases sintéticas no modelo publicado pela ANEEL, serviços de IA simulados e
nenhuma credencial real. Cobrem:

- preparação e consulta das bases, bloqueio de escrita, de outros arquivos e de
  tabelas não ativas, e interrupção de consultas longas;
- conversa completa, gráficos, camadas no mapa, histórico, erros e cancelamento;
- login, renovação e armazenamento de credenciais;
- servidor MCP, também verificado com o cliente oficial em Python, por HTTP e por
  entrada e saída padrão;
- lista oficial de publicações, download, retomada da sessão e descarga do plugin.

O ZIP foi carregado em um perfil novo do QGIS 4.4.0 Desktop: o painel respondeu,
criou a camada, leu a lista real da ANEEL e foi descarregado e recarregado.

As consultas do assistente em PostgreSQL foram conferidas em um servidor 16.2
descartável: 115 verificações com superusuário e usuário comum, entre elas 74
tentativas de ler outras tabelas, ler arquivos do servidor ou escrever, todas
recusadas. Esse servidor não tinha PostGIS; o desenho no mapa usou funções
equivalentes simuladas.

A base real CHESP 2025 (43 tabelas, 264.704 registros) foi importada para um
PostgreSQL isolado em 33 segundos, com contagens iguais e dev idêntica à
original. No QGIS 4.4.0 Desktop, ela foi editada à mão, pela IA simulada e por
MCP, sempre na dev, e também consultada localmente. O script
scripts/test_postgres_import_integration.py repete 28 verificações com base
sintética, incluindo 11 comandos que tentam alcançar a original ou o servidor.

Todas as bases ficam disponíveis ao mesmo tempo: sete anos da CHESP foram
consultados juntos no QGIS 4.4.0, dois no PostgreSQL e cinco em arquivo, e treze
bases sintéticas em arquivo superaram o limite de dez do SQLite, que passou a
valer só para uma mesma consulta.

O plugin compara o ano publicado com o período declarado na tabela BASE. O
arquivo que a ANEEL lista como CHESP 2023 traz o período de 2024 e repete as
43.303 linhas de baixa tensão de 2024, e a CHESP 2021 declara o período de
fevereiro de 2020 a janeiro de 2021; a IA e o painel avisam sobre isso.

As telas novas e as anteriores também foram exercitadas com Qt 5.15 e
PyQt 5.15.11, fora do QGIS. O QGIS 3 completo não foi testado nesta versão.

Ainda não verificados:

- respostas de contas reais de ChatGPT, Claude, Gemini, OpenAI e OpenRouter;
- bases grandes: a maior testada tem 264.704 registros;
- macOS e Linux.

## Mudança do banco de unidade

Um banco real de teste foi movido entre duas unidades NTFS e de volta, pelo código
e pela janela do QGIS 4.4.0, com camadas e IA conectadas. Cancelamento, conteúdo
divergente, destino ocupado, unidade de rede e unidade ausente deixam o banco
onde estava e não criam um banco vazio.

## Banco local

O teste de integração do banco passou na versão 0.22.0, no QGIS 4.4.0, com 10
verificações: criação do banco com pacotes oficiais, ativação do PostGIS,
preservação de registros sintéticos, reabertura, reinício, conflito de porta,
leitura pelo QGIS/GDAL e abertura automática pela interface.

Na 0.21.0 o primeiro uso falha com "Não foi possível baixar os componentes do
banco": o OSGeo moveu o PostGIS 3.6.2 para a pasta archive/ ao publicar a versão
3.7.0. A 0.22.0 procura o pacote nos dois lugares, com o mesmo checksum.

## Como reproduzir

Utilize scripts/test_plugin.py e scripts/test_managed_database_integration.py com
o Python do QGIS. O teste de integração exige os ZIPs oficiais previamente
baixados em logs/bootstrap_downloads/; veja as URLs e checksums em
managed_database.py. Bancos, credenciais e relatórios de análises locais não
acompanham esta distribuição.

A validação é descritiva e funcional. O plugin não fornece um método de previsão
de demanda validado e não substitui a avaliação de qualidade dos dados, cobertura
histórica, chaves cadastrais ou hipóteses de amostragem. Respostas geradas por IA
podem conter erros e devem ser conferidas pelo SQL e pelos dados exibidos.
