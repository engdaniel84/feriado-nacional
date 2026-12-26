# Feriado Nacional: coletor diário de preços

Este projeto busca, uma vez por dia, os preços de cerveja, carne e spirit nas lojas
(O'Briens, SuperValu, Dunnes, Tesco e Carry Out) e grava tudo no arquivo `deals.json`.
O app Android e a página HTML só baixam esse arquivo, então abrem em segundos.

## Como colocar para funcionar (uma vez só, uns 10 minutos)

1. **Crie uma conta no GitHub** (github.com), se ainda não tiver.
2. Clique em **New repository**. Nome: `feriado-nacional`. Marque **Public** e **Add a README file**. Clique em **Create repository**.
   O repositório precisa ser público, porque o app baixa o arquivo sem senha.
3. Dentro do repositório, clique em **Add file > Upload files** e arraste `scrape.py`, `requirements.txt` e `.gitignore`. Clique em **Commit changes**.
4. Crie o arquivo do agendamento: **Add file > Create new file**. No campo do nome, digite exatamente
   `.github/workflows/atualizar-precos.yml` (as barras criam as pastas sozinhas).
   Cole dentro o conteúdo do arquivo `atualizar-precos.yml` deste projeto e clique em **Commit changes**.
5. Vá na aba **Actions**. Se aparecer um botão para habilitar, clique nele.
6. Ainda em **Actions**, escolha **Atualizar preços** na lista da esquerda e clique em **Run workflow**.
   A primeira coleta leva uns 10 a 20 minutos. Quando terminar, o arquivo `deals.json` aparece no repositório.
7. Daí em diante o GitHub roda sozinho todo dia, por volta das 05:17 (hora da Irlanda no inverno).

## Endereço do arquivo (para o app e o HTML)

```
https://raw.githubusercontent.com/SEU_USUARIO/feriado-nacional/main/deals.json
```

Troque `SEU_USUARIO` pelo seu usuário do GitHub. Esse endereço vai numa linha do app
(`DEALS_URL` em `MainActivity.kt`) e numa linha do HTML (`DEALS_URL`).

## Se algo der errado

- **A rodada fica vermelha em Actions:** abra a rodada e veja o texto do passo "Coletar preços". O GitHub também manda um e-mail.
- **Uma loja some do app:** o coletor mantém os dados do dia anterior daquela loja, marcados como antigos, e o Diagnóstico do app mostra o erro. Se o erro for `HTTP 403` ou `HTTP 429`, a loja está bloqueando o acesso automático.
- **O agendamento parou:** o GitHub pausa agendamentos de repositórios sem atividade por 60 dias. Em Actions, clique em habilitar de novo.
- **Rodar na mão no computador:** `pip install -r requirements.txt`, depois `python -m playwright install chromium`, depois `python scrape.py`.

## Observações

- Os endereços das lojas ficam no começo do `scrape.py` e podem ser ajustados. Alguns são palpites (prateleiras do Tesco, buscas de carne e spirit).
- Os preços de SuperValu e Dunnes são de uma loja específica, não do país todo.
- Confira os termos de uso de cada loja antes de divulgar o app. Um teste pessoal, uma vez por dia, é bem leve, mas publicar os dados deles é outra coisa.


## O que o deals.json tem (versão 0.4)

- `items`: cada oferta de cada loja, como antes.
- `groups`: o mesmo produto (marca + tamanho do pack) de lojas diferentes, junto num cartão só, com as lojas do mais barato ao mais caro. O app e o HTML usam este campo.
- Produtos só se juntam quando marca/tipo e tamanho são iguais (4 x 440 ml não junta com 8 x 440 ml; Heineken 0.0 não junta com Heineken; carne com 5% de gordura não junta com 20%). Na dúvida, o produto fica sozinho.
- Cada loja aparece uma vez por produto, com o preço mais barato dela.
