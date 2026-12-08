# Gabay para sa Admin (round 2026-12-H)

**Unang gawin:** palitan ang admin password pagka-login. Isang account na lang ang gamit mo sa enrollment at sa faculty portal.

### Saan nakikita ang mga switch
- **Admin → Feature Flags** – dito ino-ON o OFF ang bawat bagong feature. Kapag may problema, i-OFF muna at babalik ang dating gawi.
- **Admin → Form Settings** – tatlong switch sa itaas kapag ON na ang *H CR-1*: **Edit Admission Form**, **Edit Enrollment Form**, **Upload Files**.
  - ON: puwedeng mag-edit ang student, kahit *Enrolling* o *Enrolled* na.
  - OFF: mawawala ang button at hindi tatanggapin ng system ang pagbabago.
  - Hindi kailanman mababago ng student ang program, year, section, student number at fees.

### Faculty accounts (Faculty → User Management)
- Admin lang ang may access. Dean, Program Chair at Teacher lang ang nasa listahan.
- **Dean:** lagyan ng department. Kapag wala, wala siyang makikita.
- **Program Chair:** lagyan ng isang program.
- Umalis na ang teacher? **Deactivate**, huwag Delete. Hindi na siya makaka-login pero nandoon pa rin ang grades.

### Academic Term
1. Lagyan ng start at end date ang bawat term.
2. Para magpalit ng term, pindutin ang *Open*. Basahin muna ang epekto: ilang student ang lilipat, at aling class ang hindi pa nakaka-submit.
3. Sabay nang nagpapalit ang enrollment at faculty side.
4. **Automatic:** i-ON lang kapag kumpleto ang dates at na-install na ng IT ang timer.

### Grade Submission (Faculty portal)
1. I-ON ang *H CR-6* sa Feature Flags.
2. **Unahin ang deadline,** saka pindutin ang *Open submission*. Kapag walang deadline, walang makaka-submit.
3. Puwedeng mag-extend para sa lahat o para sa isang teacher. Laging may reason.
4. Mali ang na-submit? Buksan ang class at pindutin ang *Return*, may reason din.
5. May nakalagay na **Older scores without a term**? Piliin ang tamang term kasama ang registrar. Hangga't hindi ito ginagawa, hindi makikita ng teacher ang mga lumang score na iyon.

### Grading Formula
- Version 1 = ang dating formula. Walang nabago.
- Kapag magbabago: dapat 100% ang total, tingnan ang example, piliin kung kailan magsisimula, at ilagay ang reason. Hindi gagalaw ang grades na na-submit na.

**Huwag:** magpalit ng term habang may pila sa enrollment o cashier.
