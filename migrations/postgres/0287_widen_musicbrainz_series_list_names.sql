-- depends on: 0193_create_musicbrainz_series.sql
-- MusicBrainz Delivery 2, S6: more list-like names make a series "Featured In". MusicBrainz
-- types lists as "Release group series", like real album series, and many lists are under
-- 50 albums, so only the name backstop can tell them apart (owner, 2026-12-13). Every 0193
-- rule is kept in its order; the owner's own choice (owner_kind) still wins wherever the
-- kind is read. The table holds one row per series, so the rewrite is small.
alter table integration.musicbrainz_series
  alter column computed_kind set expression as (
    case
      when coalesce(series_type, '') ~* '(award|ceremony|event|tour)' then 'featured_in'
      when member_count >= 50 then 'featured_in'
      -- List-like names: lists, rankings, charts, certifications and
      -- colour-vinyl pressings. "Best" alone or "Best of <year>", never "Best of <artist>";
      -- "Gold" only as a certification or a vinyl colour.
      when name ~* '(1001|\mgreatest\M|\mbest\M(?!\s+of\s)|\mbest\s+of\s+[0-9]{4}\M|\messential|\maward|hall of fame|\mbillboard\M|\mcharts?\M|\mrewind\M|\myear[-‐ ]end\M|\mof the year\M|\mreaders[''’]?\s+poll\M|\mcritics?\M|\malb(um|ums|en)\s+des\s+jahres\M|\malbums?\s+de\s+l[''’]\s*ann(é|e)e\M|\mtop\s+([0-9]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|hundred)\M|\m([0-9]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|hundred)\s+(best|worst|favou?rites?|loudest)\M|\mhonou?rable\s+mentions?\M|\mdisques\s+(d[''’]\s*|de\s+)(or|platine|diamant)\M|\mcertifications?\M|\mcertified\s+((double|triple|quadruple)\s+)?(gold|platinum|diamond)\M|\m(gold|platinum|diamond)\s+(albums|records|discs|certified|certifications?)\M|\m(gold|silver|clear|pink|red|blue|black|white|green|yellow|orange|purple|splatter|marbled|grey|gray|transparent|translucent|opaque|colou?red)(\s+[a-z]+)?\s+vinyl\M)' then 'featured_in'
      -- Lists named by a score, a ranking word in any language, a count of albums or
      -- records, or a critic's or artist's own picks (owner, 2026-12-13). "Best of <year>" may
      -- give two digits; "Best of <artist>" stays a series.
      when name ~* '(\m10\s*/\s*10\M|\m(beste|besten|bästa|bedste|meilleurs|mejores|migliori|worst)\M|\mbest\s+of\s+[''’]?[0-9]{2}\M|\m([0-9][0-9,.]*|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|hundred|thousand)\s+([a-z]+\s+){0,2}(albums|records|recordings|lps|plater|discs)\M|\mto\s+hear\s+before\s+you\s+die\M|\mmy\s+life\s+in\s+music\M|\mrecords\s+that\s+changed\M|\m(album|record)\s+guide\M)' then 'featured_in'
      else 'series'
    end
  );
