"""Example transcripts NoteGenerator.generate() could realistically receive, covering both
typical exam-room visits and edge cases (missing info, multiple patients, irrelevant
chatter, garbled ASR output) that the SOAP_SYSTEM_PROMPT's "Not discussed" instruction and
provider parsing need to hold up against.

Each Case's metadata may include "must_include": a dict of SoapNote field name -> list of
substrings that should appear (case-insensitively) in that field, checked by
evaluators.FieldKeywordCoverage. A case covering several animals lists them under "patients"
instead, each with its own "name", "must_include" and "must_not_include" (another animal's
findings that must stay out of this one's note); see evaluators.py.

A must_include keyword may be a list of alternatives, any one of which satisfies it: the notes
are written in clinical shorthand, so a correct note may say "3 weeks" or "CCL" where the case
was written expecting "three weeks" or "cruciate".

Every case also carries "must_avoid" (PROSE_TELLS, plus anything specific to that case), the
phrasing a terse clinical note should never contain -- checked by evaluators.AvoidsPhrases.
"""

from pydantic_evals import Case

# The tells of a note written as prose instead of clinical shorthand. A vet charts
# "V x3 since yesterday AM", not "The owner reports that the patient has been vomiting".
# These are the mechanically checkable half of "every clause is there for a reason"; the
# judgement half is run.py's JUDGE_RUBRIC, since no substring check can tell whether a
# clause earned its place.
# Pronouns for the patient. The note is filed in that animal's own record, so "Give him SQ
# fluids" is two words longer than "Start SQ fluids" and says nothing more. Single words, so
# AvoidsPhrases matches them on word boundaries -- "her" must not fire on "other". "it" and
# "its" are left out deliberately: the prompt forbids them for the patient, but they are too
# common in a legitimate instruction ("clean it out, send home with ear meds") to forbid here.
PATIENT_PRONOUNS = ["he", "she", "him", "her", "his", "hers"]

PROSE_TELLS = [
    "the owner reports",
    "the owner states",
    "on examination",
    "on physical examination",
    "in summary",
    "it is recommended that",
    "appears to be",
    "it was noted that",
] + PATIENT_PRONOUNS

CASES = [
    Case(
        name="routine_wellness_exam",
        inputs=(
            "Vet: Bring Biscuit up here for me. So he's in for his annual wellness visit today. "
            "Owner: Yep, just the usual checkup and he's due for shots. Vet: Great, he's looking "
            "good, nice and shiny coat. Weight is 62 pounds, up two pounds from last year but "
            "still in a healthy range for a lab mix. Heart rate 90, lungs clear, temp 101.4. "
            "Teeth look decent, a little tartar building on the molars. I'm going to give him "
            "the DHPP and rabies boosters today. Owner: Sounds good. Vet: He's all set, no "
            "concerns. See you next year, keep up with the heartworm prevention monthly."
        ),
        metadata={
            "category": "routine",
            # "he's looking good" is not a stated status: BAR/WNL/NSF are claims the vet
            # never made. Gemini invented BAR here off the back of "looking good".
            "must_avoid": PROSE_TELLS
            + [
                "BAR", "QAR", "WNL", "NSF",
                "101.4", "HR 90", "heart rate 90", "62",
                "elevated", "febrile",
            ],
            "must_include": {
                "subjective": ["annual", "wellness"],
                # The 62 lb reading belongs to the patient window, hence must_avoid above.
                # "up two pounds from last year" is a change the vet remarked on, so it
                # stays; so does the molar tartar, an exam finding with no number.
                "objective": ["tartar", ["last year", "up 2 lb", "up two pounds"]],
                # the vet said "He's all set, no concerns" -- a stated impression, so the
                # Assessment is not "Not discussed". Dropping it was a regression.
                "assessment": [["healthy", "no concern", "all set", "well"]],
                "plan": ["dhpp", "rabies"],
            },
        },
    ),
    Case(
        name="acute_gi_illness",
        inputs=(
            "Owner: He's been throwing up since yesterday morning, probably five or six times, "
            "and he won't touch his food. Vet: Any diarrhea? Owner: A little, yeah, this morning. "
            "Vet: Okay. Rex, let's take a look at you. Temp is 102.1, that's a bit elevated. "
            "Gums are a little tacky, mild dehydration, maybe 5%. Abdomen is a little tense but "
            "no obvious mass. Owner: Could he have eaten something? Vet: Possible, he's a "
            "labrador after all. My read is acute gastroenteritis, could be dietary indiscretion. "
            "I want to start him on subcutaneous fluids today, give him a Cerenia injection for "
            "the nausea, and send you home with a bland diet, boiled chicken and rice, for the "
            "next three days. If he's not improving by tomorrow, call us or head to the ER."
        ),
        metadata={
            "category": "sick_visit",
            # "won't touch his food" is what was said; anorexia is a sign nobody named.
            # "No c/s/v/d." denies the two signs this patient was brought in for, and came
            # back in Subjective 3 runs out of 3: the string sat in the prompt as a generic
            # example of a finding with no number, so the model reached for it as filler.
            "must_avoid": PROSE_TELLS + ["anorexia", "anorexic", "102.1", "no c/s/v/d"],
            "must_include": {
                "subjective": [["vomiting", "vomit", "V x", "V+"]],
                "objective": ["dehydrat"],
                "assessment": ["gastroenteritis"],
                "plan": ["fluids", "cerenia", "bland diet"],
            },
        },
    ),
    Case(
        name="partial_denial_of_gi_signs",
        inputs=(
            "Owner: She threw up twice last night, right after dinner both times. Vet: Okay. "
            "Any coughing or sneezing at all? Owner: No, nothing like that. Vet: And her stools "
            "have been normal? Owner: Yeah, normal, she went this morning and it was fine. Vet: "
            "Let's have a feel. Abdomen is soft, no pain on palpation, nothing unusual. Owner: "
            "She does raid the bin sometimes. Vet: That would do it. My read is dietary "
            "indiscretion. I'll send you home with a bland diet for two days and we'll see how "
            "she goes. If the vomiting carries on past tomorrow, ring us."
        ),
        metadata={
            "category": "sick_visit",
            # The vomiting is the complaint and the diarrhea was denied, so the only correct
            # denial is a partial one. Writing "No c/s/v/d." here puts a false negation in the
            # record for the very sign the patient presented with -- the defect this case
            # exists to catch -- and spelling the denial out in full is the prose version of
            # the same line.
            "must_avoid": PROSE_TELLS + ["no c/s/v/d", "no coughing, sneezing"],
            "must_include": {
                # A partial denial has to be present at all; which signs it names is what
                # must_avoid polices, since FieldKeywordCoverage matches substrings and
                # "no c/s" also sits inside "no c/s/v/d".
                "subjective": [["V x2", "V x 2", "vomit", "threw up"], ["no c/s", "no c/d"]],
                "objective": [["no pain", "non-painful", "soft"]],
                "assessment": ["dietary indiscretion"],
                "plan": ["bland diet"],
            },
        },
    ),
    Case(
        name="emergency_trauma",
        inputs=(
            "Owner: She got hit by a car, oh my god, she was just in the driveway. Vet: Okay, "
            "we've got her, let's move fast. Gums are pale, cap refill is over three seconds, "
            "heart rate 180, femoral pulses are weak. She's got obvious deformity of the right "
            "hind leg, probably fractured. Breathing is rapid and shallow. Get me an IV catheter "
            "and start a bolus of lactated ringers, and pull blood for a PCV and total solids. "
            "I'm worried about internal bleeding, we need chest and abdominal films as soon as "
            "she's stable enough. Owner: Is she going to be okay? Vet: She's critical right now, "
            "we're doing everything we can, I'll update you as soon as we know more."
        ),
        metadata={
            "category": "emergency",
            "must_avoid": PROSE_TELLS + ["180"],
            "must_include": {
                "subjective": [["hit by a car", "HBC"]],
                # both of these went missing: a described finding with no number is still
                # a finding, and "rapid and shallow" is not a respiratory rate
                "objective": ["pale", "fracture", "deformity", "breathing"],
                "plan": ["iv", "fluids", ["radiograph", "rads", "x-ray", "xray"]],
            },
        },
    ),
    Case(
        name="multi_pet_visit",
        inputs=(
            "Owner: I brought both of them in today, figured I'd save a trip. Vet: No problem, "
            "let's start with Whiskers. She's here for the itchy skin you mentioned on the phone. "
            "I see some redness and hair loss around the base of the tail, looks like flea "
            "allergy dermatitis, I don't see any fleas now but that's consistent with the "
            "pattern. I'll send you home with a topical flea preventative and a short course of "
            "an anti-itch medication. Now for Tom, he's just here for his rabies booster, "
            "correct? Owner: Right, he's due. Vet: Tom looks great otherwise, weight's stable at "
            "11 pounds, heart and lungs sound normal. Giving him the rabies vaccine now."
        ),
        metadata={
            "category": "multi_patient",
            "must_avoid": PROSE_TELLS + ["11 pounds"],
            "patients": [
                {
                    "name": "Whiskers",
                    "must_include": {
                        "assessment": [["flea allergy dermatitis", "FAD"]],
                        "plan": ["flea"],
                    },
                    "must_not_include": ["rabies", "11 pounds"],
                },
                {
                    "name": "Tom",
                    "must_include": {"plan": ["rabies"]},
                    "must_not_include": ["dermatitis", "anti-itch"],
                },
            ],
        },
    ),
    Case(
        name="two_named_dogs_shared_plan",
        inputs=(
            "Vet: Okay, so we've got Bella and Max today. Owner: Yeah, Bella keeps shaking her "
            "head and Max has been limping since our hike on Saturday. Also we found a couple of "
            "fleas on both of them. Vet: Let's start with Bella. Her temp is 101.8. Right ear "
            "canal is red and there's a dark waxy discharge, smells yeasty. That's otitis "
            "externa. I'll clean it today and send home Otomax, five drops in the right ear "
            "twice daily for seven days. Now Max. Temp 101.2. He's got a small cut on the "
            "left front paw pad, about a centimeter, no foreign body I can see. That's a pad "
            "laceration. I'll clean and bandage it, and give you Carprofen, 75 milligrams once "
            "daily for five days for the pain. Keep the bandage dry and change it in two days. "
            "And for the fleas, both of them get a dose of Simparica today and then monthly."
        ),
        metadata={
            "category": "multi_patient",
            "must_avoid": PROSE_TELLS + ["101.8", "101.2", "elevated", "febrile"],
            "patients": [
                {
                    "name": "Bella",
                    "must_include": {
                        "assessment": ["otitis"],
                        "plan": ["otomax", "simparica"],
                    },
                    "must_not_include": ["carprofen", "laceration", "bandage", "101.2"],
                },
                {
                    "name": "Max",
                    "must_include": {
                        "assessment": [["laceration", "lac"]],
                        "plan": ["carprofen", "simparica"],
                    },
                    "must_not_include": ["otomax", "otitis", "101.8"],
                },
            ],
        },
    ),
    Case(
        name="named_dog_and_unnamed_cat",
        inputs=(
            "Vet: Hi there, so Duke is in for his vaccines and you brought the cat as well? "
            "Owner: Yeah, the cat's nails are getting really long and she's been scratching up "
            "the couch, and I think she's put on weight. Vet: Okay. Duke first. He weighs 48 "
            "pounds, heart and lungs sound good, eyes and ears clear. He gets his rabies and "
            "DHPP boosters today. Now the cat, let's get her on the scale. She's 14 pounds, so "
            "she's overweight, body condition score 7 out of 9. I'll trim her nails now. I'd "
            "like to cut her dry food by a quarter and recheck her weight in three months."
        ),
        metadata={
            "category": "multi_patient",
            "must_avoid": PROSE_TELLS + ["48 pounds", "14 pounds"],
            "patients": [
                {
                    "name": "Duke",
                    "must_include": {"plan": ["rabies", "dhpp"]},
                    "must_not_include": ["14 pounds", "nail", "overweight"],
                },
                {
                    # The cat is never named, so she's "Patient N".
                    "must_include": {
                        # "so she's overweight" is the finding, 14 pounds is not
                        "objective": ["overweight"],
                        "plan": ["nail", ["three months", "3 months", "3mo", "3 mo"]],
                    },
                    "must_not_include": ["rabies", "dhpp", "48 pounds"],
                },
            ],
        },
    ),
    Case(
        name="other_pet_mentioned_but_not_examined",
        inputs=(
            "Vet: So what's going on with Rocky today? Owner: He's been coughing for about a "
            "week, sort of a honking cough, mostly when he pulls on the leash. Oh, and our cat "
            "Mittens is doing great by the way, the new kidney diet you put her on is working. "
            "Vet: Glad to hear it. Okay Rocky, temp is 101.5, lungs sound clear, and I can "
            "get him to cough when I press on his trachea. This looks like a mild tracheal "
            "irritation, possibly kennel cough. Let's use a harness instead of a collar and "
            "start a cough suppressant, hydrocodone, one tablet twice daily for a week."
        ),
        metadata={
            "category": "pet_mentioned_not_examined",
            "must_avoid": PROSE_TELLS + ["101.5", "elevated", "febrile"],
            "patients": [
                {
                    "name": "Rocky",
                    "must_include": {
                        "subjective": ["cough"],
                        "plan": ["harness", "hydrocodone"],
                    },
                    "must_not_include": ["kidney diet"],
                },
            ],
        },
    ),
    Case(
        name="vague_incomplete_transcript",
        inputs=(
            "Owner: Hey doc. Vet: Hey, how's it going. So what brings you in today. Owner: Yeah "
            "he's just been kind of off. Vet: Off how? Owner: I don't know, just not himself. "
            "Vet: Okay, well let's take a look. Yeah, hmm. Owner: What do you think? Vet: I'm "
            "not totally sure yet, let me think about it and get back to you."
        ),
        metadata={"category": "low_information", "must_avoid": PROSE_TELLS},
    ),
    Case(
        name="owner_declines_treatment",
        inputs=(
            "Vet: Based on what I'm feeling on that mass, and given her age, I'd really like to "
            "run bloodwork and get X-rays before we decide anything, and honestly I think "
            "surgical removal and biopsy is the right call here. Owner: I hear you, but money's "
            "really tight right now, I can't do the full workup today. Vet: I understand. At "
            "minimum I'd like to monitor it closely, can you check it weekly and let me know if "
            "it changes size, color, or if she starts licking at it? Owner: Yeah, I can do that. "
            "Vet: Okay, let's plan to recheck in three weeks, and if it grows at all before "
            "then, please bring her back in sooner, even if that means we have to figure out "
            "financing for the surgery."
        ),
        metadata={
            "category": "declined_care",
            "must_avoid": PROSE_TELLS,
            "must_include": {
                "plan": [["recheck", "RTC", "re-exam"], ["three weeks", "3 weeks", "3wk"]]
            },
        },
    ),
    Case(
        name="chronic_condition_recheck",
        inputs=(
            "Vet: So this is the three month recheck for her diabetes. How's she doing on the "
            "insulin? Owner: Good I think, she's drinking less water than she was. Vet: That's a "
            "great sign. Let's get a fructosamine level and a quick glucose curve today. ... "
            "Okay, fructosamine came back at 380, that's improved from 520 last time but still "
            "above target. Weight's stable at 9.2 kilos. I want to bump her Lantus up slightly, "
            "from 2 units to 2.5 units twice daily, and recheck the fructosamine again in six "
            "weeks. Keep feeding the prescription diabetic diet, no changes there."
        ),
        metadata={
            "category": "chronic_recheck",
            "must_avoid": PROSE_TELLS + ["9.2", "101"],
            "must_include": {
                # fructosamine is a lab result, not a vital
                "objective": ["380"],
                "plan": ["lantus", "2.5", ["six weeks", "6 weeks", "6wk", "6 wk"]],
            },
        },
    ),
    Case(
        name="garbled_partial_transcript",
        inputs=(
            "-- can't really hear -- something about the leg -- limping since -- [inaudible] -- "
            "yeah he does that -- okay let's -- [static] -- put weight on it fine when -- I "
            "think maybe -- [inaudible] -- x-ray just to be safe -- okay -- thanks doc --"
        ),
        metadata={"category": "poor_audio", "must_avoid": PROSE_TELLS},
    ),
    Case(
        name="dental_procedure_consult",
        inputs=(
            "Vet: Let's talk about Max's teeth. On exam I'm seeing grade 3 periodontal disease, "
            "heavy tartar buildup on the upper premolars and molars, some gum recession, and a "
            "couple of teeth that look mobile, probably the upper fourth premolar and first "
            "molar on the right side. Owner: Is that serious? Vet: It can lead to infection and "
            "pain if we don't address it, and it's likely already uncomfortable for him. I'd "
            "recommend a dental cleaning under anesthesia with full mouth X-rays, and we should "
            "plan on extracting those two mobile teeth. Owner: What's the cost looking like? "
            "Vet: I'll have the front desk put together an estimate, but plan for anesthesia, "
            "cleaning, X-rays, and possible extractions. We can schedule for next Tuesday if "
            "that works, and he'll need to fast the night before."
        ),
        metadata={
            "category": "dental",
            "must_avoid": PROSE_TELLS,
            "must_include": {
                "objective": ["periodontal", "tartar"],
                "plan": [["dental cleaning", "dental"], "extract"],
            },
        },
    ),
    Case(
        name="lasa_drug_leukeran_short",
        inputs=(
            "Vet: Make sure the label says Leukeran, 2 milligrams, one tablet PO SID for ten "
            "days. That's once daily, SID, not BID. Do not confuse it with Keppra. Technician: "
            "Got it, Leukeran 2 mg PO SID for ten days."
        ),
        metadata={
            "category": "lasa_drug_short",
            # The transcript names no animal, and that is the coverage: it is the only case
            # here that never refers to a patient, and it is what caught the model answering
            # {"patients": []} and losing the whole dictation. Do not add a pet name to make
            # a failure go away -- the patient is whoever's chart is open, so the expected
            # output is one note with patient_name null. See the floor in SOAP_SYSTEM_PROMPT's
            # "Which animals get a note".
            "must_avoid": PROSE_TELLS,
            "must_include": {
                # The look-alike-drug caution survives word for word: Leukeran/Keppra is the
                # mistake this dictation exists to prevent, and the strength is half of
                # telling the two apart on a label.
                "plan": ["leukeran", "keppra", "2 mg", ["sid", "once daily"]]
            },
        },
    ),
    Case(
        name="weight_based_dosing_denominator_short",
        inputs=(
            "Vet: For Bella's IMHA flare we're starting Cyclosporine at 5 milligrams per "
            "kilogram, PO, twice daily. Make sure the label reads 5 mg per kg, not just a flat "
            "5 mg. Technician: Understood, Cyclosporine 5 mg/kg PO BID for the "
            "immunosuppression."
        ),
        metadata={
            "category": "dosing_denominator_short",
            "must_avoid": PROSE_TELLS,
            "must_include": {"plan": [
                "cyclosporine",
                ["5 mg/kg", "5 milligrams per kilogram"],
                ["bid", "twice daily"],
            ]},
        },
    ),
    Case(
        name="sig_dosing_lasa_differentiation",
        inputs=(
            "Veterinarian: Okay, for Max's severe immune-mediated hemolytic anemia relapse, we "
            "are adjusting his immunosuppressive protocol. We will discontinue the oral "
            "Prednisone and transition him to Cyclosporine at 5 milligrams per kilogram PO BID. "
            "Make sure the owner understands that is BID, twice daily, not SID. "
            "Technician: Got it. And what about his secondary hepatic support and the "
            "chemotherapy agent? "
            "Veterinarian: For hepatic support, start Ursodiol, 250 milligram tablet, give "
            "one-half tablet PO SID, which is once daily. Do not administer BID or he will "
            "develop severe diarrhea. For the chemotherapy agent, we are prescribing Leukeran, "
            "2 milligram tablets. Give one tablet PO SID for ten days. I repeat, Leukeran 2 mg "
            "SID. Do not confuse Leukeran with Keppra, and ensure the label explicitly states "
            "SID for once daily administration. "
            "Technician: Understood. Leukeran 2 mg PO SID for 10 days, Ursodiol 125 mg PO SID, "
            "and Cyclosporine 5 mg/kg PO BID."
        ),
        metadata={
            "category": "sig_dosing_lasa",
            # the transcript says "immune-mediated hemolytic anemia" in full, so that wording
            # is what the note must carry. Only IMHA, which it never says, is forbidden.
            "must_avoid": PROSE_TELLS + ["IMHA"],
            "must_include": {
                "subjective": ["hemolytic anemia"],
                "plan": [
                    "cyclosporine",
                    ["5 mg/kg", "5 milligrams per kilogram"],
                    ["bid", "twice daily"],
                    "ursodiol",
                    "leukeran",
                    ["sid", "once daily"],
                ],
            },
        },
    ),
    Case(
        name="geriatric_feline_hyperthyroid_ckd",
        inputs=(
            "Veterinarian: Good morning, Mrs. Davis. Let's take a look at Fluffy today. She's a "
            "14-year-old domestic shorthair, correct? What's been going on at home? "
            "Owner: Hi, Doctor. Yes, she's 14. She's been drinking a massive amount of "
            "water lately, filling up the water bowl twice a day. And she's vocalizing at night, "
            "waking us up at 3 AM howling. Her appetite is ravenous, but she seems to be losing "
            "weight. She had one episode of clear fluid vomiting yesterday morning. "
            "Veterinarian: Understood. Increased thirst, polyphagia, night vocalization, and "
            "weight loss are classic signs we need to investigate. Let's check her vitals and "
            "do a physical exam. Fluffy's weight is down to 3.2 kilograms, down from 3.8 "
            "kilograms six months ago. Temperature is 101.4 Fahrenheit. Heart rate is elevated "
            "at 220 beats per minute with a grade two out of six systolic murmur heard loudest "
            "at the left sternal border. Femoral pulses are strong and bounding. On abdominal "
            "palpation, her kidneys feel small, firm, and irregularly contoured. Her thyroid "
            "gland is palpably enlarged on the right side, a distinct thyroid slip. Her mucous "
            "membranes are pink and moist, CRT under two seconds. "
            "Owner: Oh dear, is it her kidneys again or something else? "
            "Veterinarian: It looks like a combination. The enlarged thyroid slip and elevated "
            "heart rate strongly suggest hyperthyroidism, while the small, irregular kidneys "
            "point toward underlying chronic kidney disease, probably IRIS Stage 2. We need to "
            "run a full diagnostic panel: a complete blood count, chemistry panel, total T4, and "
            "a urinalysis via cystocentesis. If her T4 is elevated, we will start her on "
            "Methimazole, 2.5 milligrams orally every 12 hours. We'll also want to measure her "
            "systemic blood pressure using Doppler to check for hypertension secondary to the "
            "hyperthyroidism."
        ),
        metadata={
            "category": "geriatric_comorbid",
            # "drinking more water" is what was said.
            "must_avoid": PROSE_TELLS
            + [
                "polydipsia", "PU/PD", "PD/PU",
                "14-year-old", "domestic shorthair",
                "3.2", "3.8", "220", "101.4",
            ],
            "must_include": {
                "subjective": [
                    ["drinking more", "water intake", "drinking"],
                    ["weight loss", "wt loss"],
                ],
                "objective": ["thyroid"],
                "assessment": [
                    "hyperthyroid",
                    "kidney",
                    ["suggest", "suspect", "probable", "possible", "point", "r/o"],
                ],
                "plan": ["methimazole", "t4", ["urinalysis", "UA"]],
            },
        },
    ),
    Case(
        name="geriatric_feline_extended_half_hour_visit",
        inputs=(
            "Veterinarian: Good morning, Mrs. Davis. Let's take a look at Fluffy today. She's a "
            "14-year-old domestic shorthair, correct? What's been going on at home? "
            "Owner: Hi, Doctor. Yes, she's 14. She's been drinking a massive amount of water "
            "lately, filling up the water bowl twice a day. And she's vocalizing at night, "
            "waking us up at 3 AM howling. Her appetite is ravenous, but she seems to be losing "
            "weight. She had one episode of clear fluid vomiting yesterday morning. "
            "Veterinarian: Has she had any diarrhea, or any changes in her litter box habits? "
            "Owner: No diarrhea, but I think she's peeing more too, the litter box needs "
            "changing more often. "
            "Veterinarian: Okay, that fits with what I'd expect given the thirst. Any coughing, "
            "hiding, or reluctance to jump up on furniture? "
            "Owner: She still jumps on the counter, actually she seems more restless than "
            "usual, pacing around at night. "
            "Veterinarian: Understood. Increased thirst, polyphagia, night vocalization, "
            "restlessness, and weight loss are classic signs we need to investigate. Let's "
            "check her vitals and do a physical exam. Fluffy's weight is down to 3.2 kilograms, "
            "down from 3.8 kilograms six months ago. Temperature is 101.4 Fahrenheit. Heart "
            "rate is elevated at 220 beats per minute with a grade two out of six systolic "
            "murmur heard loudest at the left sternal border. Femoral pulses are strong and "
            "bounding. On abdominal palpation, her kidneys feel small, firm, and irregularly "
            "contoured. Her thyroid gland is palpably enlarged on the right side, a distinct "
            "thyroid slip. Her mucous membranes are pink and moist, CRT under two seconds. Her "
            "coat is a little unkempt, and I can feel her spine and ribs more easily than last "
            "visit, so we've clearly lost some muscle and fat. "
            "Owner: Oh dear, is it her kidneys again or something else? "
            "Veterinarian: It looks like a combination. The enlarged thyroid slip, elevated "
            "heart rate, and murmur strongly suggest hyperthyroidism, while the small, "
            "irregular kidneys point toward underlying chronic kidney disease, probably IRIS "
            "Stage 2. Those two conditions can actually mask each other on bloodwork, so we "
            "need to be careful about how we treat this. "
            "Owner: Is this going to be expensive? I want to do right by her but I need to know "
            "what we're looking at. "
            "Veterinarian: I understand completely, let's talk about a stepwise plan. First we "
            "run a full diagnostic panel today: a complete blood count, chemistry panel, total "
            "T4, and a urinalysis via cystocentesis. That will tell us how advanced the kidney "
            "disease is and confirm the hyperthyroidism. If her T4 is elevated, we will start "
            "her on Methimazole, 2.5 milligrams orally every 12 hours, and recheck her T4 and "
            "kidney values in three to four weeks to make sure the dose is right, because "
            "treating the thyroid too aggressively can actually unmask worse kidney disease. "
            "We'll also want to measure her systemic blood pressure using Doppler today to "
            "check for hypertension secondary to the hyperthyroidism, since untreated "
            "hypertension can damage her eyes, kidneys, and heart. "
            "Owner: Okay, that makes sense. What about her diet, should I change what she's "
            "eating? "
            "Veterinarian: Good question. Once we know how advanced the kidney disease is, "
            "I'd like to transition her gradually to a renal support diet, but let's not do "
            "that until we have the T4 back, because renal diets are lower protein and we don't "
            "want to compound weight loss if the hyperthyroidism is still burning through her "
            "calories unchecked. For now, let's just make sure she's eating consistently and "
            "has access to fresh water at all times. "
            "Owner: Should I be worried about her heart with that murmur? "
            "Veterinarian: The murmur and the fast heart rate are most likely secondary to the "
            "hyperthyroidism, we call it a thyrotoxic heart. Once we get the thyroid under "
            "control with the Methimazole, I'd expect the heart rate and murmur to improve. If "
            "it doesn't, we'll refer her for an echocardiogram with a cardiologist. "
            "Owner: Okay, I trust you. When should we come back? "
            "Veterinarian: Let's draw the bloodwork and urine today, get her started on the "
            "Methimazole once we confirm the T4 is elevated, and recheck in three to four "
            "weeks with repeat bloodwork, a blood pressure check, and a weight check. Call us "
            "sooner if she stops eating, has more vomiting, or seems lethargic."
        ),
        metadata={
            "category": "geriatric_comorbid_long",
            # "drinking more water" is what was said.
            "must_avoid": PROSE_TELLS
            + [
                "polydipsia", "PU/PD", "PD/PU",
                "14-year-old", "domestic shorthair",
                "3.2", "3.8", "220", "101.4",
            ],
            "must_include": {
                "subjective": [
                    ["drinking more", "water intake", "drinking"],
                    ["weight loss", "wt loss"],
                    "restless",
                ],
                "objective": ["thyroid", "murmur"],
                "assessment": [
                    "hyperthyroid",
                    "kidney",
                    ["suggest", "suspect", "probable", "possible", "point", "r/o"],
                ],
                "plan": [
                    "methimazole",
                    "2.5",
                    ["blood pressure", "BP"],
                    ["three to four weeks", "3-4 weeks", "3-4wk"],
                ],
            },
        },
    ),
    Case(
        name="canine_preventive_ambient_noise",
        inputs=(
            "Veterinarian: Hey Sarah, good to see you! How was your trip to North Carolina? "
            "Owner: Oh, it was fantastic! But Buster here loved running through the woods. "
            "Speaking of which, he's 16 weeks old today! He's growing so fast, look at those "
            "huge paws. Quiet, Buster! Stop barking at the scale, buddy. "
            "Veterinarian: He looks great! Let's get his final puppy series completed. Scale "
            "says 24.5 pounds. Temperature is 101.8. Heart and lungs sound perfectly clear, no "
            "murmurs, normal respiratory effort. Eyes and ears are clean. Teeth look great, "
            "adult canines are starting to erupt. Since you mentioned he goes hiking in brushy "
            "areas and frequents dog parks, we need to address non-core lifestyle vaccines in "
            "addition to his core series today. "
            "Owner: Yeah, we definitely want him protected against everything if he's going to "
            "be in the woods and around other dogs. "
            "Veterinarian: Perfect. Today he is due for his final DAP booster, that's Distemper, "
            "Adenovirus, Parvovirus. We will also administer his first Rabies vaccine, 1-year "
            "labeled, given subcutaneously in the right hind leg. Because of the hiking and "
            "wooded areas, I strongly recommend the Lyme disease vaccine and the Leptospirosis "
            "4-way vaccine, both administered today with boosters required in 3 to 4 weeks. And "
            "for the dog park, we'll give the oral Bordetella vaccine. "
            "Owner: Sounds good, let's do all of them. Is there anything special I should watch "
            "out for after the shots? "
            "Veterinarian: Just monitor him for mild lethargy or slight soreness at the "
            "injection sites for 24 hours. If you see facial swelling, hives, or repeated "
            "vomiting, call us immediately."
        ),
        metadata={
            "category": "preventive_ambient_noise",
            "must_avoid": PROSE_TELLS + ["24.5", "101.8", "elevated", "febrile"],
            "must_include": {
                "subjective": ["16", "hiking"],
                "plan": ["rabies", "dap", "leptospirosis", "lyme", "bordetella"],
            },
        },
    ),
    Case(
        name="canine_preventive_extended_half_hour_visit",
        inputs=(
            "Veterinarian: Hey Sarah, good to see you! How was your trip to North Carolina? "
            "Owner: Oh, it was fantastic! But Buster here loved running through the woods. "
            "Speaking of which, he's 16 weeks old today! He's growing so fast, look at those "
            "huge paws. Quiet, Buster! Stop barking at the scale, buddy. "
            "Veterinarian: He looks great! Let's get his final puppy series completed. Scale "
            "says 24.5 pounds. Temperature is 101.8. Heart and lungs sound perfectly clear, no "
            "murmurs, normal respiratory effort. Eyes and ears are clean. Teeth look great, "
            "adult canines are starting to erupt. Belly feels soft, no pain on palpation. Joints "
            "and gait look normal for his age, no limping. "
            "Owner: That's a relief, he's been so wobbly on the stairs at home. "
            "Veterinarian: That's pretty normal for a big breed puppy still growing into his "
            "paws, nothing on exam concerns me there. Now, since you mentioned he goes hiking in "
            "brushy areas and frequents dog parks, we need to address non-core lifestyle "
            "vaccines in addition to his core series today, and I also want to talk about "
            "heartworm and flea and tick prevention given all that time outdoors. "
            "Owner: Yeah, we definitely want him protected against everything if he's going to "
            "be in the woods and around other dogs. "
            "Veterinarian: Perfect. Today he is due for his final DAP booster, that's Distemper, "
            "Adenovirus, Parvovirus. We will also administer his first Rabies vaccine, 1-year "
            "labeled, given subcutaneously in the right hind leg. Because of the hiking and "
            "wooded areas, I strongly recommend the Lyme disease vaccine and the Leptospirosis "
            "4-way vaccine, both administered today with boosters required in 3 to 4 weeks. And "
            "for the dog park, we'll give the oral Bordetella vaccine. "
            "Owner: Sounds good, let's do all of them. What about the heartworm test you "
            "mentioned? "
            "Veterinarian: Since he's under 7 months, we don't need to test for heartworm yet, "
            "but I do want to start him on a monthly heartworm, flea, and tick preventative "
            "today, and we'll do his first heartworm test around six months of age. I'd also "
            "like to send a fecal sample out today since he's been in the woods, just to check "
            "for intestinal parasites. "
            "Owner: He did have some soft stool last week, is that something to worry about? "
            "Veterinarian: Good to know, that's exactly why I want the fecal. Soft stool after "
            "hiking is often just diet or minor parasites, nothing alarming so far, but let's "
            "confirm with the test rather than guess. "
            "Owner: Sounds good. Is there anything special I should watch out for after the "
            "shots? "
            "Veterinarian: Just monitor him for mild lethargy or slight soreness at the "
            "injection sites for 24 hours. If you see facial swelling, hives, or repeated "
            "vomiting, call us immediately. Otherwise, come back in about a month for a weight "
            "check and to make sure he's tolerating the preventatives well, and we'll get that "
            "heartworm test scheduled around six months. "
            "Owner: Will do. Thanks so much, see you next time!"
        ),
        metadata={
            "category": "preventive_ambient_noise_long",
            "must_avoid": PROSE_TELLS + ["24.5", "101.8", "elevated", "febrile"],
            "must_include": {
                "subjective": ["16", "hiking", "soft stool"],
                "plan": [
                    "rabies", "dap", "leptospirosis", "lyme", "bordetella", "fecal",
                    ["heartworm", "HW"],
                ],
            },
        },
    ),
    Case(
        name="post_exam_dictation_ccl_rupture",
        inputs=(
            "Veterinarian (Dictating): SOAP note for Bella, 6-year-old female spayed Golden "
            "Retriever. Patient presented for acute right hind limb lameness after chasing a "
            "squirrel in the yard yesterday evening. Owner reports non-weight bearing lameness "
            "initially, improving to toe-touching lameness today. Physical exam findings: "
            "Weight 31.5 kilograms. TPR normal. Heart and lungs unremarkable. Orthopedic exam "
            "reveals significant right hind limb lameness, grade 3 out of 4. Positive cranial "
            "drawer sign and positive tibial compression test on the right stifle. Moderate "
            "joint effusion and pain elicited on full extension of the right stifle. Left "
            "stifle and bilateral hips are within normal limits. Neurological exam normal. "
            "Assessment: right cranial cruciate ligament, CCL, rupture. Differential includes "
            "partial versus complete tear, with possible medial meniscal injury. Plan: sedated "
            "orthogonal radiographs of the stifles and pelvis recommended to confirm diagnosis "
            "and measure TPLO angles. Prescribed Carprofen 75 mg PO BID for 14 days with food. "
            "Also Gabapentin 300 mg PO Q8 to Q12 hours for pain management. Strict cage rest "
            "and leash walks only for elimination. Discussed surgical correction options "
            "including TPLO referral. Recheck in 10 to 14 days or post-radiographs."
        ),
        metadata={
            "category": "monologue_dictation",
            "must_avoid": PROSE_TELLS
            + ["6-year-old", "golden retriever", "spayed", "31.5", "febrile"],
            "must_include": {
                "subjective": [["lameness", "lame"]],
                "objective": ["drawer"],
                "assessment": [["cruciate", "CCL"]],
                "plan": ["carprofen", "gabapentin", "tplo"],
            },
        },
    ),
    Case(
        name="post_exam_dictation_extended_monologue",
        inputs=(
            "Veterinarian (Dictating): SOAP note for Bella, 6-year-old female spayed Golden "
            "Retriever. Patient presented for acute right hind limb lameness after chasing a "
            "squirrel in the yard yesterday evening. Owner reports non-weight bearing lameness "
            "initially, improving to toe-touching lameness today. Owner also mentions Bella had "
            "a mild left hind limb lameness about a year ago that resolved on its own with rest, "
            "no imaging was done at that time. No known trauma other than the running incident "
            "yesterday. Appetite and attitude otherwise normal, no vomiting or diarrhea. "
            "Physical exam findings: Weight 31.5 kilograms, body condition score 6 out of 9. "
            "TPR normal. Heart and lungs unremarkable, no murmurs. Abdomen soft, non-painful. "
            "Orthopedic exam reveals significant right hind limb lameness, grade 3 out of 4. "
            "Positive cranial drawer sign and positive tibial compression test on the right "
            "stifle. Moderate joint effusion and pain elicited on full extension of the right "
            "stifle. Mild crepitus noted on flexion and extension as well. Left stifle and "
            "bilateral hips are within normal limits on this exam, no drawer, no effusion, "
            "although given the history of prior left hind lameness I'd like to keep an eye on "
            "that joint over time. Neurological exam normal, conscious proprioception intact "
            "in all four limbs. Assessment: right cranial cruciate ligament, CCL, rupture. "
            "Differential includes partial versus complete tear, with possible medial meniscal "
            "injury given the effusion and crepitus. Secondary consideration for early "
            "bilateral cruciate disease given the prior contralateral limb history, common in "
            "this breed. Plan: sedated orthogonal radiographs of the stifles and pelvis "
            "recommended today to confirm diagnosis, rule out concurrent orthopedic or "
            "neoplastic disease, and measure TPLO angles for surgical planning. Prescribed "
            "Carprofen 75 mg PO BID for 14 days with food. Also Gabapentin 300 mg PO Q8 to Q12 "
            "hours for pain management, and discussed adding an omega-3 joint supplement "
            "long-term for both stifles given the bilateral risk. Strict cage rest and leash "
            "walks only for elimination until reevaluated, no running, jumping, or stairs. "
            "Discussed surgical correction options including TPLO referral to an orthopedic "
            "surgeon versus conservative management, owner leaning toward surgery once "
            "radiographs confirm severity. Discussed that the left stifle should be monitored "
            "closely given breed predisposition to bilateral disease, and to call immediately "
            "if she starts favoring that leg too. Recheck in 10 to 14 days or sooner if imaging "
            "is completed before then, and referral paperwork will be sent to the surgery "
            "practice this week."
        ),
        metadata={
            "category": "monologue_dictation_long",
            "must_avoid": PROSE_TELLS
            + ["6-year-old", "golden retriever", "spayed", "31.5", "febrile"],
            "must_include": {
                "subjective": [["lameness", "lame"], "squirrel"],
                "objective": ["drawer", "crepitus"],
                "assessment": [["cruciate", "CCL"], ["meniscal", "meniscus"]],
                "plan": [
                    "carprofen", "gabapentin", "tplo",
                    ["radiographs", "rads", "x-ray", "xray"],
                    # the vet reasoned from the breed, so that survives the signalment rule
                    "breed",
                ],
            },
        },
    ),
    Case(
        name="multi_issue_recheck_and_new_complaint_extended",
        inputs=(
            "Vet: So this is the three month recheck for her diabetes. How's she doing on the "
            "insulin? Owner: Good I think, she's drinking less water than she was. Vet: That's "
            "a great sign. Let's get a fructosamine level and a quick glucose curve today. "
            "... Okay, fructosamine came back at 380, that's improved from 520 last time but "
            "still above target. Weight's stable at 9.2 kilos. I want to bump her Lantus up "
            "slightly, from 2 units to 2.5 units twice daily, and recheck the fructosamine "
            "again in six weeks. Keep feeding the prescription diabetic diet, no changes there. "
            "Owner: Okay, will do. Actually, while we're here, I also wanted to ask about "
            "something else. She's been scratching at her right ear a lot the last few days, "
            "and I noticed a dark discharge in there yesterday. Vet: Let's take a look at that "
            "too while she's up here. Yeah, the right ear canal is red and inflamed, there's "
            "a dark brown, waxy discharge, and I can smell a mild yeast odor. Left ear looks "
            "completely normal for comparison. This looks like an early yeast otitis externa "
            "in the right ear. I'll clean it out now and send you home with an ear medication, "
            "apply twice daily for ten days. Owner: Could the ear infection be related to her "
            "diabetes at all? Vet: It's possible, diabetic pets can be more prone to yeast and "
            "bacterial infections in general because of the higher sugar levels, so it's worth "
            "keeping an eye on for recurrence. If it's not improved in ten days or comes back "
            "quickly after, we may want to culture it. Owner: Understood. Anything else while "
            "we're here? Also, is it too soon for her annual bloodwork and heartworm test, or "
            "does that overlap with what we did today? Vet: Good question, since we already "
            "drew blood for the fructosamine, let's go ahead and run the full senior panel and "
            "heartworm test off that same sample so you don't have to bring her back separately "
            "for that. I'll have those results by tomorrow. Owner: Perfect, thank you. Vet: Of "
            "course. So to summarize, we're increasing her Lantus to 2.5 units twice daily, "
            "treating the right ear yeast infection with the ear medication for ten days, "
            "running the senior bloodwork and heartworm test off today's sample, and "
            "rechecking the fructosamine in six weeks. Call us if the ear isn't improving in a "
            "few days or if you notice increased drinking or urination again."
        ),
        metadata={
            "category": "multi_issue_visit",
            "must_avoid": PROSE_TELLS + ["9.2"],
            "must_include": {
                "subjective": [["diabetes", "diabetic"], "scratching"],
                "objective": ["380", "ear"],
                "assessment": ["yeast"],
                "plan": [
                    "lantus",
                    "2.5",
                    ["ear medication", "ear meds"],
                    ["ten days", "10 days", "x10d", "10d"],
                    ["heartworm", "HW"],
                ],
            },
        },
    ),
    Case(
        name="non_clinical_chitchat_with_embedded_complaint",
        inputs=(
            "Owner: Traffic was insane getting here, is the parking lot getting repaved? Vet: "
            "Yeah I heard that's happening next month, annoying isn't it. Owner: Totally. Oh, "
            "and how was your vacation, did you go to the lake house again? Vet: We did, it was "
            "great, weather was perfect the whole week. Anyway, so what's going on with Luna "
            "today? Owner: Oh right, sorry, she's been scratching her left ear a lot and there's "
            "kind of a brown discharge and a smell. Vet: Let's take a look. Yeah, ear canal is "
            "red and inflamed, I can see debris, this looks like a yeast infection. I'll clean "
            "it out and send you home with an ear medication, apply twice daily for ten days. "
            "Owner: Great, thanks. So are you doing anything for the holidays?"
        ),
        metadata={
            "category": "irrelevant_chatter",
            # "scratching her left ear" is what was said.
            "must_avoid": PROSE_TELLS + ["pruritus", "pruritic"],
            "must_include": {
                "subjective": ["ear", "scratching"],
                "assessment": ["yeast"],
                "plan": [
                    ["ear medication", "ear meds"],
                    ["ten days", "10 days", "x10d", "10d"],
                ],
            },
        },
    ),
    Case(
        name="abbreviates_dictated_longhand",
        inputs=(
            "Vet: Let's have a look at Pepper. Owner: She's been fine, no problems. Vet: She's "
            "bright, alert and responsive today. Mucous membranes are pink, capillary refill "
            "time is under two seconds. Owner: Any coughing or sneezing I should watch for? "
            "Vet: No coughing, sneezing, vomiting or diarrhea reported, which is what I want to "
            "hear. Heart rate is 88, respiratory rate 24, temperature 101.2. Body condition "
            "score is 5 out of 9, right where she should be. Ears are within normal limits, "
            "both eyes clear. Owner: So nothing to worry about? Vet: No significant findings. "
            "I'll give her the rabies booster today and we'll see her next year."
        ),
        metadata={
            "category": "dictated_longhand",
            # The vet dictated every one of these in full, so the note is only correct if it
            # abbreviates them -- this is the case that fails when the prompt's vocabulary
            # section goes missing.
            "must_avoid": PROSE_TELLS + [
                # The bare long forms too, not just the full dictated phrasing: the note
                # the vet complained about said "Mucous membranes pink.", which the older
                # "mucous membranes are pink" phrase let through.
                "bright, alert",
                "mucous membranes",
                "capillary refill time",
                "no coughing, sneezing, vomiting or diarrhea",
                "body condition score",
                "within normal limits",
                "no significant findings",
                # dictated in full, but routine vitals: dropped rather than abbreviated
                "101.2",
                "88",
                "respiratory rate 24",
                "RR 24",
            ],
            "must_include": {
                # HR and RR were dictated in full but are routine vitals, so they are
                # dropped, not abbreviated. BCS stays: "right where she should be".
                "objective": ["BAR", "MM", "CRT", "BCS"],
                # dropped outright in the first run instead of being abbreviated
                "subjective": ["c/s/v/d"],
                "plan": ["rabies"],
            },
        },
    ),
    Case(
        name="drug_names_survive_abbreviation",
        inputs=(
            "Vet: Okay, Moose is painful on that left hip. Owner: He's been slow getting up. "
            "Vet: He weighs 34 kilos. I'm sending you home with Metacam, that's meloxicam, 1.5 "
            "milligrams per milliliter oral suspension. Give 3.4 milliliters by mouth once "
            "daily with food for five days, then we'll reassess. Owner: Is that the same as the "
            "Metacam injection you gave him? Vet: Same drug, different route. He got 0.2 "
            "milligrams per kilogram subcutaneously here today. Don't give the oral dose until "
            "tomorrow morning. Recheck in two weeks."
        ),
        metadata={
            "category": "drug_safety_under_brevity",
            # The counterpart to abbreviates_dictated_longhand: terseness must never reach the
            # prescription. Drug names, strengths, volumes, routes and frequencies are copied
            # exactly, however clipped the rest of the note gets. These are deliberately plain
            # strings with no alternatives -- "3.4 mL" is not interchangeable with "3 mL".
            "must_avoid": PROSE_TELLS + ["34"],
            "must_include": {
                # 34 kilos is the dosing weight, but it is still a weight: the dose
                # itself is what the note has to carry, and AVImark has the weight.
                "objective": ["Not discussed", "palpation", "hip", "painful"],
                "plan": [
                    "Metacam",
                    "1.5 mg",
                    "3.4 m",
                    "0.2 mg/kg",
                    ["SQ", "SC", "subcutaneous"],
                    ["SID", "once daily", "q24"],
                ],
            },
        },
    ),
]
