# Come funziona

## Dal movimento alla notifica
1. La telecamera segnala movimento o persona; Home Assistant chiama `POST /api/innesco`.
2. Il servizio crea subito l'evento e risponde con il suo ID: la notifica parte senza attendere.
   Per le telecamere in `filtra` invece risponde a fine analisi, e la notifica parte solo se c'è una persona.
3. In sottofondo chiede a MediaMTX finestre di 3 s, da 1 s prima a circa 17 s dopo, e ne analizza un
   fotogramma al secondo. Si ferma alla prima finestra con una persona.
4. Salva esito, foto migliore e riquadro. Il video si estrae solo quando lo apri.

## Video dal vivo
Per le telecamere in `segreti.json` si guarda prima il flusso secondario, circa due immagini al secondo:
1. Il movimento apre il video. Si guarda finché non passano `diretta_secondi` dall'ultimo scatto, 100 s al massimo.
2. Se compare una persona si risponde subito; poi la foto viene sostituita con quella della registrazione, più nitida.
   Il video resta aperto per `diretta_sorveglia`: uno scatto in quel periodo trova la Nonna già pronta.
3. Se non compare nessuno si ricontrolla la registrazione. Un nuovo scatto la interrompe e si torna al vivo: così
   chi arriva dopo un cambio di luce non aspetta.

Se il video dal vivo non si apre o si interrompe vale la sola registrazione. Qui non c'è pausa dopo un'analisi a vuoto.
Il flusso principale non va bene: con un'immagine completa ogni 8 s ne servono altrettanti per aprirlo.

## Perché così
- **Registrazione, non istantanee:** nessun carico in più sulle telecamere, e si può guardare indietro.
- **Decodifica completa:** i soli keyframe (anche uno ogni 8 s) perderebbero i passaggi brevi.
- **15 secondi:** con 5 s, chi entrava tardi nell'inquadratura non veniva visto.
- **Soglia 0,70:** nelle prove i falsi arrivavano a 0,64, le persone vere partivano da 0,78.
- **Piedi nella zona:** esclude chi passa per strada anche se il corpo entra nell'area.

## Debounce, per telecamera
| Situazione | Nuovi inneschi |
|---|---|
| Analisi in corso, entro 9 s dal primo | uniti all'evento (`ripetizioni`): quel tratto viene già guardato |
| Analisi in corso, più tardi | in coda; se intanto si trova una persona, uniti all'evento |
| Dopo una persona, o con riconoscimento spento | uniti per 60 s |
| Dopo un'analisi a vuoto | in coda per 10 s, poi 20, 40, 60; si azzera dopo 10 minuti di quiete |

La coda diventa un evento nuovo e si guarda dalla registrazione, attorno a ogni scatto: chi arriva subito dopo
un falso allarme non si perde. In coda restano al massimo 4 scatti, il primo e i tre più recenti.

**Sensore rimasto acceso:** se la telecamera perde il segnale di fine movimento, in Home Assistant il sensore resta
acceso e il movimento successivo non fa scattare nulla. Una seconda automazione controlla ogni 3 secondi se la
telecamera ha ripetuto il segnale, e in quel caso avvia lo stesso l'analisi.

Le analisi di telecamere diverse si mettono in coda: una alla volta.

## Impostazioni (`config.json`)
| Voce | |
|---|---|
| `riconoscimento` | `true` o `false` per telecamera; se manca, acceso |
| `soglia_persona`, `soglia_animale` | sicurezza minima, da 0 a 1 |
| `secondi_prima`, `secondi_dopo` | finestra analizzata |
| `pausa_dopo_persona`, `pausa_senza_persona`, `pausa_massima` | debounce, in secondi |
| `diretta_secondi`, `diretta_sorveglia` | durata del video dal vivo: 20 e 180 se mancano |
| `video_prima`, `video_dopo` | durata del video dell'evento |
| `giorni_eventi`, `giorni_foto_senza_persona` | conservazione |
| `modello_colori` | `rgb` (OpenCV Zoo) o `bgr` (YOLOX originale) |
| `thread` | thread della CPU per il modello |
| `utenti_tailscale` | chi entra senza chiave; lo compila `installa.sh` |

## Accessi
Dalla rete serve la chiave; via Tailscale basta essere il proprietario. `/api/innesco` accetta solo
programmi dello stesso computer. MediaMTX ascolta solo su `127.0.0.1`.

## Manutenzione
Modifica, prova, installa, poi pubblica:

    python3 -m unittest discover -s prove
    sudo bash installa.sh
    git add -A && git commit -m "Descrizione" && git push

- **Prima volta, in ogni copia:** `git config core.hooksPath .githooks` attiva il blocco dei segreti.
- **Parole private:** scrivile in `.segreti-locali`, una per riga (nomi, cognomi, host). Non viene pubblicato.
- **Configurazioni reali** (`config.json`, `zone.json`, `installa.env`, `segreti.json`, i `.yaml` e `.yml` senza
  `.esempio`): restano fuori da git, quindi vanno salvate a parte.
- **Log:** `journalctl -u eventi-telecamere`
- **Cambiare modello:** `MODELLO` in `installa.env`, vedi README.
- **onnxruntime:** a ogni aggiornamento verifica che `ORT_DISABLE_TELEMETRY` sia ancora valido.
