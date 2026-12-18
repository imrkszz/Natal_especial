# Nosso Primeiro Natal 🎄✨

Um presente de Natal interativo em pixel art feito especialmente para funcionar no **PC** e no **celular (modo horizontal)** como um único arquivo `index.html` autocontido.

## Como colocar no ar no GitHub Pages (link para mandar pra ela)
1. Envie o repositório local para o GitHub:
   ```bash
   git push -u origin main
   ```
2. Acesse `https://github.com/imrkszz/Natal_especial` → **Settings** → **Pages**.
3. Em **Build and deployment** → **Branch**, selecione **`main`** e pasta **`/ (root)`**, depois clique em **Save**.
4. Em cerca de 1 minuto o link estará no ar em:
   `https://imrkszz.github.io/Natal_especial/`

## Como editar ou trocar o Discord Webhook no futuro
1. Edite o arquivo local `webhook.txt` (ele está listado no `.gitignore` para nunca expor a URL pura no GitHub) com a URL do seu Discord Webhook.
2. Rode o script de build (requer Python 3 + Pillow):
   ```bash
   python tools/build.py
   ```
3. O `index.html` será regerado automaticamente com todas as sprites otimizadas e o webhook ofuscado.

## Controles
- **PC:** `WASD` ou `Setas` para andar • `E`, `Espaço` ou `Enter` para interagir • `M` para mutar música.
- **Celular (horizontal):** Joystick virtual na esquerda + botão de ação na direita.

## Roadmap Futuro (Próxima Etapa)
- **Entrada à direita do mapa — Batalha de Bolinha de Neve (Multiplayer):** A lateral direita da clareira foi mantida livre para receber futuramente uma plaquinha/passagem para uma arena 1v1 em tempo real (via WebRTC/PeerJS ou Supabase Realtime), onde vocês dois poderão se enfrentar jogando bolinhas de neve com as sprites de vocês!

