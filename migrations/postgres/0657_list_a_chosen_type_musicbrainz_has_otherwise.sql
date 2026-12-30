-- depends on: 0655_give_each_user_their_own_contributions.sql
-- depends on: 0600_create_local_album_types.sql
-- MusicBrainz Delivery 8: an album whose type was chosen in the app (library.local_album_types, source 'user') is
-- listed under "Type" while MusicBrainz's release group says another type, not only while it says none. The row is
-- kept per album: a change of the choice and a change of MusicBrainz's types each refresh the albums they are about.

-- Whether a release group with these types is not yet of the app's type `chosen`. A secondary type asks only to be
-- among MusicBrainz's; a plain primary type asks for no secondary one beside it. A box set and a split have no
-- MusicBrainz type, so they never differ. musicbrainz_seeding.has_release_types says the same for the review.
create or replace function library.album_type_differs_on_musicbrainz(
  chosen text, group_primary text, group_secondary text[])
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  with wanted as (
    select case when chosen in ('ep', 'single', 'broadcast', 'other') then chosen
                when chosen in ('boxset', 'split', 'unknown') then null else 'album' end as primary_type,
           case when chosen in ('studio', 'ep', 'single', 'broadcast', 'other', 'boxset', 'split', 'unknown') then null
                else case chosen when 'dj_mix' then 'dj-mix' when 'mixtape_street' then 'mixtape/street'
                     else chosen end end as secondary_type),
  held as (
    select coalesce(array_agg(lower(btrim(given))), '{}') as secondary from unnest(group_secondary) given)
  select chosen is not null and wanted.primary_type is not null and nullif(btrim(group_primary), '') is not null
    and not (lower(btrim(group_primary)) = wanted.primary_type
             and case when wanted.secondary_type is null then cardinality(held.secondary) = 0
                      else wanted.secondary_type = any(held.secondary) end)
  from wanted cross join held
$$;

-- The code of the one country a Discogs release names: by its name as Discogs writes it, or by its code. Null for a
-- region or several countries ("UK & Europe"). The table below is a copy: its source is `_COUNTRY_CODES` in
-- music_app/services/discogs_edition_scoring.py (the names of music_app/services/country_names.py's COUNTRY_NAMES and
-- Discogs's own short forms), with each code added under itself. A change there asks for a new migration with this
-- function again; tests/py/test_musicbrainz_contributions_postgres.py compares every name of the source with it.
-- The name's case is folded by ICU, so that it does not depend on the database's locale.
create or replace function library.discogs_country_code(named text)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select '{"ad":"AD","ae":"AE","af":"AF","afghanistan":"AF","ag":"AG","ai":"AI","al":"AL","albania":"AL","algeria":"DZ",
    "am":"AM","american samoa":"AS","andorra":"AD","angola":"AO","anguilla":"AI","antarctica":"AQ",
    "antigua and barbuda":"AG","ao":"AO","aq":"AQ","ar":"AR","argentina":"AR","armenia":"AM","aruba":"AW","as":"AS",
    "at":"AT","au":"AU","australia":"AU","austria":"AT","aw":"AW","ax":"AX","az":"AZ","azerbaijan":"AZ","ba":"BA",
    "bahamas":"BS","bahrain":"BH","bangladesh":"BD","barbados":"BB","bb":"BB","bd":"BD","be":"BE","belarus":"BY",
    "belgium":"BE","belize":"BZ","benin":"BJ","bermuda":"BM","bf":"BF","bg":"BG","bh":"BH","bhutan":"BT","bi":"BI",
    "bj":"BJ","bl":"BL","bm":"BM","bn":"BN","bo":"BO","bolivia":"BO","bosnia and herzegovina":"BA","botswana":"BW",
    "bouvet island":"BV","bq":"BQ","br":"BR","brazil":"BR","british indian ocean territory":"IO",
    "british virgin islands":"VG","brunei":"BN","bs":"BS","bt":"BT","bulgaria":"BG","burkina faso":"BF","burundi":"BI",
    "bv":"BV","bw":"BW","by":"BY","bz":"BZ","ca":"CA","cambodia":"KH","cameroon":"CM","canada":"CA","cape verde":"CV",
    "caribbean netherlands":"BQ","cayman islands":"KY","cc":"CC","cd":"CD","central african republic":"CF","cf":"CF",
    "cg":"CG","ch":"CH","chad":"TD","chile":"CL","china":"CN","christmas island":"CX","ci":"CI","ck":"CK","cl":"CL",
    "cm":"CM","cn":"CN","co":"CO","cocos (keeling) islands":"CC","colombia":"CO","comoros":"KM","congo":"CG",
    "cook islands":"CK","costa rica":"CR","cr":"CR","croatia":"HR","cs":"CS","cu":"CU","cuba":"CU","cura\u00e7ao":"CW",
    "cv":"CV","cw":"CW","cx":"CX","cy":"CY","cyprus":"CY","cz":"CZ","czech republic":"CZ","czechia":"CZ",
    "czechoslovakia":"XC","c\u00f4te d''ivoire":"CI","de":"DE","denmark":"DK","dj":"DJ","djibouti":"DJ","dk":"DK",
    "dm":"DM","do":"DO","dominica":"DM","dominican republic":"DO","dr congo":"CD","dz":"DZ","east germany":"XG",
    "ec":"EC","ecuador":"EC","ee":"EE","eg":"EG","egypt":"EG","eh":"EH","el salvador":"SV","equatorial guinea":"GQ",
    "er":"ER","eritrea":"ER","es":"ES","estonia":"EE","eswatini":"SZ","et":"ET","ethiopia":"ET","europe":"XE",
    "falkland islands":"FK","faroe islands":"FO","fi":"FI","fiji":"FJ","finland":"FI","fj":"FJ","fk":"FK","fm":"FM",
    "fo":"FO","fr":"FR","france":"FR","french guiana":"GF","french polynesia":"PF","french southern territories":"TF",
    "ga":"GA","gabon":"GA","gambia":"GM","gb":"GB","gd":"GD","ge":"GE","georgia":"GE","germany":"DE","gf":"GF","gg":"GG",
    "gh":"GH","ghana":"GH","gi":"GI","gibraltar":"GI","gl":"GL","gm":"GM","gn":"GN","gp":"GP","gq":"GQ","gr":"GR",
    "greece":"GR","greenland":"GL","grenada":"GD","gs":"GS","gt":"GT","gu":"GU","guadeloupe":"GP","guam":"GU",
    "guatemala":"GT","guernsey":"GG","guinea":"GN","guinea-bissau":"GW","guyana":"GY","gw":"GW","gy":"GY","haiti":"HT",
    "heard island and mcdonald islands":"HM","hk":"HK","hm":"HM","hn":"HN","honduras":"HN","hong kong":"HK","hr":"HR",
    "ht":"HT","hu":"HU","hungary":"HU","iceland":"IS","id":"ID","ie":"IE","il":"IL","im":"IM","in":"IN","india":"IN",
    "indonesia":"ID","io":"IO","iq":"IQ","ir":"IR","iran":"IR","iraq":"IQ","ireland":"IE","is":"IS","isle of man":"IM",
    "israel":"IL","it":"IT","italy":"IT","jamaica":"JM","japan":"JP","je":"JE","jersey":"JE","jm":"JM","jo":"JO",
    "jordan":"JO","jp":"JP","kazakhstan":"KZ","ke":"KE","kenya":"KE","kg":"KG","kh":"KH","ki":"KI","kiribati":"KI",
    "km":"KM","kn":"KN","kosovo":"XK","kp":"KP","kr":"KR","kuwait":"KW","kw":"KW","ky":"KY","kyrgyzstan":"KG","kz":"KZ",
    "la":"LA","laos":"LA","latvia":"LV","lb":"LB","lc":"LC","lebanon":"LB","lesotho":"LS","li":"LI","liberia":"LR",
    "libya":"LY","liechtenstein":"LI","lithuania":"LT","lk":"LK","lr":"LR","ls":"LS","lt":"LT","lu":"LU",
    "luxembourg":"LU","lv":"LV","ly":"LY","ma":"MA","macao":"MO","madagascar":"MG","malawi":"MW","malaysia":"MY",
    "maldives":"MV","mali":"ML","malta":"MT","marshall islands":"MH","martinique":"MQ","mauritania":"MR",
    "mauritius":"MU","mayotte":"YT","mc":"MC","md":"MD","me":"ME","mexico":"MX","mf":"MF","mg":"MG","mh":"MH",
    "micronesia":"FM","mk":"MK","ml":"ML","mm":"MM","mn":"MN","mo":"MO","moldova":"MD","monaco":"MC","mongolia":"MN",
    "montenegro":"ME","montserrat":"MS","morocco":"MA","mozambique":"MZ","mp":"MP","mq":"MQ","mr":"MR","ms":"MS",
    "mt":"MT","mu":"MU","mv":"MV","mw":"MW","mx":"MX","my":"MY","myanmar":"MM","mz":"MZ","na":"NA","namibia":"NA",
    "nauru":"NR","nc":"NC","ne":"NE","nepal":"NP","netherlands":"NL","new caledonia":"NC","new zealand":"NZ","nf":"NF",
    "ng":"NG","ni":"NI","nicaragua":"NI","niger":"NE","nigeria":"NG","niue":"NU","nl":"NL","no":"NO",
    "norfolk island":"NF","north korea":"KP","north macedonia":"MK","northern mariana islands":"MP","norway":"NO",
    "np":"NP","nr":"NR","nu":"NU","nz":"NZ","om":"OM","oman":"OM","pa":"PA","pakistan":"PK","palau":"PW",
    "palestine":"PS","panama":"PA","papua new guinea":"PG","paraguay":"PY","pe":"PE","peru":"PE","pf":"PF","pg":"PG",
    "ph":"PH","philippines":"PH","pitcairn islands":"PN","pk":"PK","pl":"PL","pm":"PM","pn":"PN","poland":"PL",
    "portugal":"PT","pr":"PR","ps":"PS","pt":"PT","puerto rico":"PR","pw":"PW","py":"PY","qa":"QA","qatar":"QA",
    "re":"RE","ro":"RO","romania":"RO","rs":"RS","ru":"RU","russia":"RU","rw":"RW","rwanda":"RW","r\u00e9union":"RE",
    "sa":"SA","saint barth\u00e9lemy":"BL","saint helena":"SH","saint kitts and nevis":"KN","saint lucia":"LC",
    "saint martin":"MF","saint pierre and miquelon":"PM","saint vincent and the grenadines":"VC","samoa":"WS",
    "san marino":"SM","saudi arabia":"SA","sb":"SB","sc":"SC","sd":"SD","se":"SE","senegal":"SN","serbia":"RS",
    "serbia and montenegro":"CS","seychelles":"SC","sg":"SG","sh":"SH","si":"SI","sierra leone":"SL","singapore":"SG",
    "sint maarten":"SX","sj":"SJ","sk":"SK","sl":"SL","slovakia":"SK","slovenia":"SI","sm":"SM","sn":"SN","so":"SO",
    "solomon islands":"SB","somalia":"SO","south africa":"ZA","south georgia and the south sandwich islands":"GS",
    "south korea":"KR","south sudan":"SS","soviet union":"SU","spain":"ES","sr":"SR","sri lanka":"LK","ss":"SS",
    "st":"ST","su":"SU","sudan":"SD","suriname":"SR","sv":"SV","svalbard and jan mayen":"SJ","sweden":"SE",
    "switzerland":"CH","sx":"SX","sy":"SY","syria":"SY","sz":"SZ","s\u00e3o tom\u00e9 and pr\u00edncipe":"ST",
    "taiwan":"TW","tajikistan":"TJ","tanzania":"TZ","tc":"TC","td":"TD","tf":"TF","tg":"TG","th":"TH","thailand":"TH",
    "timor-leste":"TL","tj":"TJ","tk":"TK","tl":"TL","tm":"TM","tn":"TN","to":"TO","togo":"TG","tokelau":"TK",
    "tonga":"TO","tr":"TR","trinidad and tobago":"TT","tt":"TT","tunisia":"TN","turkey":"TR","turkmenistan":"TM",
    "turks and caicos islands":"TC","tuvalu":"TV","tv":"TV","tw":"TW","tz":"TZ","u.s. outlying islands":"UM",
    "u.s. virgin islands":"VI","ua":"UA","ug":"UG","uganda":"UG","uk":"GB","ukraine":"UA","um":"UM",
    "united arab emirates":"AE","united kingdom":"GB","united states":"US","uruguay":"UY","us":"US","usa":"US",
    "ussr":"SU","uy":"UY","uz":"UZ","uzbekistan":"UZ","va":"VA","vanuatu":"VU","vatican city":"VA","vc":"VC","ve":"VE",
    "venezuela":"VE","vg":"VG","vi":"VI","vietnam":"VN","vn":"VN","vu":"VU","wallis and futuna":"WF",
    "western sahara":"EH","wf":"WF","worldwide":"XW","ws":"WS","xc":"XC","xe":"XE","xg":"XG","xk":"XK","xw":"XW",
    "ye":"YE","yemen":"YE","yt":"YT","yu":"YU","yugoslavia":"YU","za":"ZA","zambia":"ZM","zimbabwe":"ZW","zm":"ZM",
    "zw":"ZW","\u00e5land islands":"AX"}'::jsonb ->> lower(btrim(named) collate "und-x-icu")
$$;

-- What a release leaves empty that its Discogs release states, by field: the one test of "Barcode, date, links".
-- The list holds a row while this is not empty, and the review shows exactly these values.
create or replace function library.release_detail_values(
  release_barcode text, release_date text, release_country text,
  discogs_barcodes text[], discogs_date text, discogs_country text)
returns jsonb language sql immutable parallel safe set search_path = pg_catalog as $$
  select jsonb_strip_nulls(jsonb_build_object(
    'barcode', case when nullif(btrim(release_barcode), '') is null and cardinality(valid.codes) = 1 then valid.codes[1] end,
    'date', case when nullif(btrim(release_date), '') is null then nullif(btrim(discogs_date), '') end,
    'country', case when nullif(btrim(release_country), '') is null then library.discogs_country_code(discogs_country) end))
  from (select coalesce(array_agg(code) filter (where library.is_valid_barcode(code)), '{}') as codes
        from unnest(discogs_barcodes) code) valid
$$;

-- 0653's function with the type's rule above, one test of a release's missing details, and titles proposed only where Discogs has a release for the album:
-- the files alone change no title on MusicBrainz. Nothing else of it changes.
create or replace function library.refresh_album_contributions(selected bigint[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.save_contribution_items(selected, '{}', '{}', (
    with facts as (
      -- The names shown: a correction from its place in the Edits Queue on, else the tag's.
      select albums.id, albums.library_id, coalesce(albums.corrected_title, albums.title) as title,
             coalesce(albums.corrected_album_artist, artists.name) as artist,
             decision.release_group_mbid,
             case when decision.state = 'release' then decision.release_mbid end as release_mbid,
             flagged.reasons, lookups.mb_needs_update is not null as edition_missing,
             -- No type on MusicBrainz, or another one than was chosen here. A type the app derived is no word against it.
             groups.mbid is not null and (groups.primary_type is null or types.source = 'user'
               and library.album_type_differs_on_musicbrainz(
                 types.album_type, groups.primary_type, groups.secondary_types)) as type_open,
             exists (select 1 from library.web_facts facts
                     where facts.library_id = albums.library_id and facts.album_key = albums.album_key
                       and facts.musicbrainz_has_at is null and facts.field <> 'note') as has_facts,
             -- A release Discogs has for the album: the source outside the files that a change of titles needs.
             coalesce(fallback.discogs_release_id, case when lookups.state = 'found' then lookups.discogs_release_id end,
                      case when editions.state = 'matched' then editions.discogs_release_id end) is not null as has_discogs,
             -- What the decided release leaves empty and its own Discogs release says.
             exists (
               select 1
               from integration.musicbrainz_releases releases
               join integration.discogs_releases discogs on discogs.id = coalesce(
                 fallback.discogs_release_id, case when lookups.state = 'found' then lookups.discogs_release_id end,
                 case when editions.state = 'matched' then editions.discogs_release_id end)
               left join integration.discogs_release_musicbrainz_releases link
                 on link.discogs_release_id = discogs.id and link.release_mbid = releases.mbid
               where decision.state = 'release' and releases.mbid = decision.release_mbid
                 and (link.how = 'tracks'
                      or (link.how = 'url_relation'
                          or editions.discogs_release_id = discogs.id and editions.fit = 'exact')
                        and library.release_detail_values(
                              releases.barcode, releases.release_date::text, releases.country, discogs.barcodes,
                              coalesce(discogs.released, discogs.release_year)::text, discogs.country) <> '{}')) as has_details,
             -- 0537's labels: the check ended for the present tags, nothing else found a release, and the owner
             -- has not put it away (their word on the album leaves a missing edition listed).
             editions.discogs_lacks is not null and not editions.search_outdated
               and (editions.not_on_discogs is null
                    or editions.not_on_discogs = 'album' and editions.discogs_lacks = 'edition')
               and fallback.discogs_release_id is null
               and (lookups.state = 'found' and lookups.discogs_release_id is not null) is not true as discogs_lacks
      from library.local_albums albums
      left join library.local_artists artists on artists.id = albums.artist_id
      left join library.local_album_musicbrainz_releases decision
        on decision.library_id = albums.library_id and decision.album_key = albums.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
      left join library.local_album_types types on types.album_id = albums.id
      left join library.local_album_discogs_releases fallback
        on fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
      left join library.local_album_discogs_lookups lookups
        on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
      left join library.local_album_discogs_editions editions
        on editions.library_id = albums.library_id and editions.album_key = albums.album_key
      cross join lateral (
        select coalesce(array_agg(flags.reason), '{}') as reasons
        from library.musicbrainz_contribution_flags flags
        where flags.library_id = albums.library_id and flags.album_key = albums.album_key
          and flags.target_kind = 'album') flagged
      where albums.id = any(selected)
    )
    select jsonb_agg(jsonb_build_object(
      'library_id', facts.library_id, 'kind', gap.kind, 'album_id', facts.id, 'target_mbid', gap.target_mbid,
      'title', facts.title, 'artist', facts.artist))
    from facts cross join lateral (values
      ('add_release', null::uuid, 'missing_from_musicbrainz' = any(reasons)),
      ('add_edition', release_group_mbid, not 'missing_from_musicbrainz' = any(reasons)
         and (edition_missing or 'musicbrainz_no_matching_edition' = any(reasons))),
      -- A release whose tracks hold a heading is not taken for the album's, so none may be named.
      ('tracklist', release_mbid, has_discogs and ('musicbrainz_tracklist_malformed' = any(reasons)
         or release_mbid is not null and 'part_number_style' = any(reasons))),
      ('track_lengths', release_mbid, release_mbid is not null
         and 'musicbrainz_track_length_missing' = any(reasons)),
      ('credits', release_mbid, release_mbid is not null
         and 'credit_repeats_artist' = any(reasons)),
      ('release_details', release_mbid, has_details),
      ('release_type', release_group_mbid, type_open),
      ('release_facts', coalesce(release_mbid, release_group_mbid),
         release_group_mbid is not null and has_facts and 'musicbrainz_lacks_web_facts' = any(reasons)),
      ('discogs_missing', null, 'missing_from_discogs' = any(reasons) or discogs_lacks),
      ('discogs_facts', null, has_facts and 'discogs_lacks_web_facts' = any(reasons))
    ) gap(kind, target_mbid, is_open)
    where gap.is_open));
end $$;

-- A type chosen, changed or taken back. Rows the app derived are written in bulk and are not looked at.
create or replace function library.refresh_contributions_by_album_type()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  if tg_op = 'INSERT' then
    select array_agg(album_id) into changed from new_rows where source = 'user';
  elsif tg_op = 'DELETE' then
    select array_agg(album_id) into changed from old_rows where source = 'user';
  else
    -- A full join: a session keeps the plan of its first call, and a plain join planned for one row compares each old
    -- row with each new one from then on.
    select array_agg(album_id) into changed
    from new_rows full join old_rows using (album_id)
    where (new_rows.source = 'user' or old_rows.source = 'user')
      and (new_rows.source, new_rows.album_type) is distinct from (old_rows.source, old_rows.album_type);
  end if;
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

-- 0650 looked only at whether MusicBrainz has a type; now which one it has matters too.
create or replace function library.refresh_contributions_by_release_group()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  -- The rows are matched first: a join on one side's key would make the full join a plain one (see above).
  with changed_groups as materialized (
    select mbid from new_rows full join old_rows using (mbid)
    where (old_rows.primary_type, old_rows.secondary_types) is distinct from
          (new_rows.primary_type, new_rows.secondary_types)
  )
  select array_agg(distinct albums.id) into changed
  from changed_groups
  join library.local_album_musicbrainz_releases decisions on decisions.release_group_mbid = changed_groups.mbid
  join library.local_albums albums
    on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key;
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

revoke all on function library.discogs_country_code(text),
  library.release_detail_values(text, text, text, text[], text, text) from public;
grant execute on function library.discogs_country_code(text),
  library.release_detail_values(text, text, text, text[], text, text) to album_haven_app;
revoke all on function library.album_type_differs_on_musicbrainz(text, text, text[]),
  library.refresh_contributions_by_album_type() from public;

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.local_album_types', 'contributions_' || operation);
    execute format(
      'create trigger %I after %s on library.local_album_types referencing %s for each statement'
      ' execute function library.refresh_contributions_by_album_type()', 'contributions_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows' when 'delete' then 'old table as old_rows'
        else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

-- The types chosen before this migration: only those albums are gone through, once, from stored rows. Nothing is
-- recorded as chosen or submitted by it.
do $$
declare chosen bigint[];
begin
  select array_agg(album_id) into chosen from library.local_album_types where source = 'user';
  if chosen is not null then
    perform library.refresh_album_contributions(chosen);
  end if;
end $$;
