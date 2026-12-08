# Stage 9 — Policy check

Check the chosen niche and format against YouTube's monetization and content policies before anything else is planned.

```inputs
run.json
niche.json
```

- `run.json` — today's date and the chosen `niche_id`.
- `niche.json` — the chosen niche from stage 2 (scores, persona), its export metrics, top videos and channels.

Fetch the official pages below with WebFetch and quote nothing longer than one short sentence. Label policy statements `[Not measured]` and add "checked on <date>". If a page cannot be fetched, say so and rely on general knowledge, labelled as such.
- Monetization policies / inauthentic and reused content: https://support.google.com/youtube/answer/1311392
- Altered or synthetic content disclosure: https://support.google.com/youtube/answer/14328491
- Copyright: https://support.google.com/youtube/answer/2797466

```headings
## Summary
## Inauthentic and reused content risk
## AI disclosure
## Copyright, music and assets
## License notes
## Required practices
## Official policy links
## Evidence
```

- **Summary** — overall risk level (low / medium / high) with a one-paragraph reason.
- **Inauthentic and reused content risk** — what in this niche and format looks like mass-produced templates, and what keeps each video original: the creator's own script edits, a recurring invented character or narrative, varied scenes.
- **AI disclosure** — which planned content needs the "altered or synthetic" label and which does not. Cover the AI voice, synthetic visuals and any depiction of real people, places or events.
- **Copyright, music and assets** — risks typical of this niche (footage, logos, game or film assets, fonts, music) and safe sources (YouTube Audio Library, licensed or self-made assets).
- **License notes** — the ElevenLabs voice commercial-use terms to verify; open-source libraries are covered in stage 6.
- **Required practices** — a short checklist the creator follows on every video.
- **Official policy links** — URLs with checked-on dates.
