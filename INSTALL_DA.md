# Installation af CalDavPack (dansk)

Kort: hent filerne, lav en appspecifik Apple-kode, tilføj integrationen i Home Assistant og skriv koden ind.
Koden kan kun du selv skrive ind. Den må aldrig stå i filer eller chat.

## 1. Lav en appspecifik adgangskode hos Apple

Det er **ikke** din almindelige Apple-adgangskode.

1. Åbn [Apple Account](https://account.apple.com/account/manage) og log ind (Apple sender en kode til din telefon eller en anden betroet enhed).
2. Vælg **Sign-In and Security → App-Specific Passwords**.
3. Tryk på plusknappen, og kald koden fx «CalDavPack». Apple kan bede om din Apple-adgangskode igen.
4. Apple viser en kode som `xxxx-xxxx-xxxx-xxxx`. Den vises kun én gang, så kopiér den med det samme.
5. Skifter du senere Apple-kontoens adgangskode, holder alle appspecifikke koder op med at virke. Så skal du lave en ny.

## 2. Del kalendere med den konto, du logger ind med

Én konto er nok, hvis de andres kalendere er delt med den.
På iPhone: Calendar → ⓘ ved kalenderen → Add Person, med **Allow Editing**, hvis der skal kunne rettes.
Du kan også dele på [iCloud Calendar](https://www.icloud.com/calendar).
Delte kalendere skal være accepteret af modtageren.
Kalendere, der kun er delt som «View Only», kan ses, men ikke ændres.

## 3. Fjern den gamle CalDAV-integration (anbefales)

Åbn [CalDAV i Home Assistant](https://my.home-assistant.io/redirect/integration/?domain=caldav), tryk ⋮ og **Delete**.
Gør du det ikke, får de nye kalendere navne som `calendar.ellen_2`, og dit kort peger stadig på de gamle.

Har du allerede tilføjet CalDavPack, og hedder kalenderne `_2`:
1. Slet den gamle CalDAV-integration.
2. Åbn [Entities](https://my.home-assistant.io/redirect/entities/), søg på `_2`, åbn entiteten, og ret **Entity ID** (fjern `_2`).

## 4. Hent og kopiér filerne

Filerne ligger på [GitHub: ha-caldavpack](https://github.com/Vandmollevej/ha-caldavpack).
Du skal bruge mappen `custom_components/icloud_calendar`.
Den skal ligge som `/config/custom_components/icloud_calendar` på din Home Assistant.
Mappenavnet skal blive `icloud_calendar`, selv om programmet hedder CalDavPack.

Vælg én af disse:
- **Hent ZIP:** [download main.zip](https://github.com/Vandmollevej/ha-caldavpack/archive/refs/heads/main.zip), pak ud, og kopiér mappen over (fx via Samba-deling).
- **File editor:** åbn [File editor](https://my.home-assistant.io/redirect/supervisor_addon/?addon=core_configurator), opret mappen og filerne i `custom_components/icloud_calendar` (og undermappen `translations`).
- **Terminal & SSH:** kør `git clone https://github.com/Vandmollevej/ha-caldavpack.git /tmp/caldavpack && cp -r /tmp/caldavpack/custom_components/icloud_calendar /config/custom_components/`.

Genstart derefter Home Assistant: [Server controls](https://my.home-assistant.io/redirect/server_controls/) → **Restart**.

## 5. Tilføj integrationen

1. Åbn [Add integration → CalDavPack](https://my.home-assistant.io/redirect/config_flow_start/?domain=icloud_calendar), eller gå til Settings → Devices & services → Add integration og søg på **CalDavPack**.
2. Skriv din Apple Account email.
3. Sæt den appspecifikke adgangskode fra trin 1 ind i **App-specific password**.
4. Tryk **Submit**.

Hver kalender får en `calendar`-entitet, fx `calendar.ellen`, med attributterne `color` og `read_only`.
Fejler login, er koden forkert eller udløbet. Lav en ny som i trin 1.

## 6. Prøv først

Opret en testaftale i en kalender, tjek at den dukker op i Apple Calendar på iPhone, ret den, og slet den igen.
Tjek også, at en aftale lavet på iPhone dukker op her (der går højst intervallet, standard 2 minutter).

## Personer og kategorier

Settings → Devices & services → CalDavPack → Configure → **Calendar profiles**.
Vælg en kalender og sæt: Type (**Person** eller **Category**), Display name, Colour, Icon, Picture (fx `/local/ellen.jpg`) og «Pre-selected for new events».
Når du er færdig: lad kalender-feltet stå tomt og tryk Submit.
Kortet læser det fra kalenderens attributter: `kind`, `display_name`, `color`, `default_for_new_events`, `icon` og `entity_picture`.
Kalendere uden profil er `person`. Vælg kun **Category**, hvis en kalender udtrykkeligt skal være en visning.

## Andre indstillinger

Configure → **Check interval and calendars**:
- **Check for changes every**: hvor ofte iCloud spørges (30 sekunder til 1 time).
- **Calendars to show**: lad stå tomt for alle.

Service `icloud_calendar.refresh` henter ændringer med det samme.

## Hvis iCloud afviser koden

Home Assistant viser en meddelelse under Devices & services. Opret en ny appspecifik adgangskode og skriv den ind.
