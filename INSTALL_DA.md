# Installation (dansk)

## 1. Lav en appspecifik adgangskode

1. Gå til account.apple.com og log ind.
2. Vælg **Sign-In and Security → App-Specific Passwords** og opret en (kald den fx «Home Assistant»).
3. Gem koden. Skifter du senere Apple-kontoens adgangskode, holder alle appspecifikke koder op med at virke.

## 2. Del kalendere med den konto, du logger ind med

Én konto er nok, hvis de andres kalendere er delt med den (iPhone: Calendar → ⓘ ved kalenderen → Add Person, med **Allow Editing**, hvis der skal kunne rettes).
Delte kalendere skal være accepteret af modtageren.
Kalendere, der kun er delt som «View Only», kan ses, men ikke ændres.

## 3. Fjern den gamle CalDAV-integration (anbefales)

Settings → Devices & services → CalDAV → Delete.
Ellers får de nye kalendere navne som `calendar.ellen_2`, og dit kort peger stadig på de gamle.

## 4. Kopiér filerne

Kopiér mappen `custom_components/icloud_calendar` til `/config/custom_components/icloud_calendar` på din Home Assistant, og genstart Home Assistant (Settings → System → Restart).

## 5. Tilføj integrationen

Settings → Devices & services → Add integration → **iCloud Calendar**.
Skriv Apple-konto-mailen og den appspecifikke adgangskode.
Hver kalender får en `calendar`-entitet, fx `calendar.ellen`, med attributterne `color` og `read_only`.

## 6. Prøv først

Opret en testaftale i en kalender, tjek at den dukker op i Apple Calendar på iPhone, ret den, og slet den igen.
Tjek også, at en aftale lavet på iPhone dukker op her (der går højst intervallet, standard 2 minutter).

## Personer og kategorier

Settings → Devices & services → iCloud Calendar → Configure → **Calendar profiles**.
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
