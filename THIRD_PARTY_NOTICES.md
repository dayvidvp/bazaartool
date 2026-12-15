# Third-Party Notices

Bazaar Helper incorporates and adapts components from **bazaar_coach**
(<https://github.com/hearn1/bazaar_coach>), licensed under the MIT License:

- `backend/capture_mono_agent.js`: Frida Mono instrumentation agent from `hearn1/bazaar_coach`.
- `backend/mono_capture_worker.py`: Snapshot merging, deferred card/attribute backfill, and Mono attach logic adapted from `capture_mono.py`.
- `backend/mono_manager.py`: Capture status markers adapted from `capture_status.py`.
- `backend/overlay.py` & `static/overlay.*`: Frameless always-on-top PyWebView overlay geometry/collapse pattern adapted from `overlay.py` and `web/static/overlay.html`.

---

```text
MIT License

Copyright (c) 2026 Matthew Hearn

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## bazaar-companion (idee)

`backend/sim_structured.py` bouwt gevechtseffecten uit de gestructureerde `Abilities`/`Auras` van `GameData.db`
(trigger / voorwaarde / actie / doel / waarde). Ook de waardering van items als "bord met minus bord zonder"
en het gecombineerde aankoopplan in `backend/optimizer.py` (HOME-208) zijn geïnspireerd op `src/advisor.mjs`
en `src/view.mjs` van **Egecan33/bazaar-companion** (<https://github.com/Egecan33/bazaar-companion>, MIT).
Er is geen code overgenomen; de implementatie is eigen werk.

`backend/shop_advice.py` gebruikt dezelfde ideeën als `src/model.mjs` (`rerollAdvice`, `rankSell`,
`sellPlays`, `rankEnchant`) uit **Egecan33/bazaar-companion** (<https://github.com/Egecan33/bazaar-companion>, MIT):
poolafleiding voor reroll, verwachte beste trekking (E[max van N]), verkoopredenen en enchantment-rangschikking.
De implementatie is eigen werk bovenop `sim_eval`; er is geen JavaScript-code overgenomen.

`backend/plan.py` volgt het idee van een genummerd stappenplan per scherm uit `src/view.mjs`
van **Egecan33/bazaar-companion** (<https://github.com/Egecan33/bazaar-companion>, MIT), opgebouwd uit de
bestaande adviezen (`purchase_plan`, `shop_advice`, `choice_value`, `optimization`). Er is geen code overgenomen.
