"""Terms of Service and Privacy Policy texts (English and Greek).

DRAFT: written as a starting point and NOT reviewed by a lawyer. Replace the bracketed placeholders
and have both texts reviewed before launch. When a text changes, bump `LEGAL_VERSION` in the
settings so new accounts record which version they accepted.
"""

from dataclasses import dataclass
from typing import Literal

DocumentKind = Literal["terms", "privacy"]


@dataclass(frozen=True)
class Section:
    heading: str
    paragraphs: tuple[str, ...]


@dataclass(frozen=True)
class LegalDocument:
    title: str
    draft_notice: str
    updated_label: str
    intro: str
    sections: tuple[Section, ...]


_TERMS_EN = LegalDocument(
    title="Terms of Service",
    draft_notice="Draft: these terms are not final yet.",
    updated_label="Last updated",
    intro=(
        'These terms apply when you use the SportSpot app and website ("SportSpot"), operated by '
        '[Company legal name], [address] ("we"). By creating an account you accept them.'
    ),
    sections=(
        Section(
            "1. What SportSpot does",
            (
                "SportSpot lets players find sports venues, book fields and pay for them, and lets venues "
                "publish their fields, opening hours and prices. Leagues can be organised and followed in the app.",
                "The venue, not SportSpot, provides the field and is responsible for it, for its prices, "
                "opening hours, rules and cancellation policy.",
            ),
        ),
        Section(
            "2. Your account",
            (
                "You must be at least 16 years old, give accurate details and keep your sign-in methods safe. "
                "You are responsible for what happens in your account.",
                "You can delete your account at any time from Profile > Delete account.",
            ),
        ),
        Section(
            "3. Bookings and payments",
            (
                "A booking is a contract between you and the venue. The price, payment method and cancellation "
                "window are shown before you confirm.",
                "Card payments are processed by Stripe; we never see your full card details. Refunds of card "
                "payments follow the venue's cancellation policy.",
                "If you do not show up, the venue may refuse future bookings or charge you as its policy says.",
            ),
        ),
        Section(
            "4. Venues",
            (
                "Venue owners must have the right to offer their fields, keep their information, availability "
                "and prices accurate, honour confirmed bookings and treat customers' contact details confidentially.",
            ),
        ),
        Section(
            "5. Reviews and content",
            (
                "Reviews must be honest, about your own experience, and free of insults, personal data of others "
                "and advertising. We may remove content that breaks these terms or the law.",
            ),
        ),
        Section(
            "6. Acceptable use",
            (
                "Do not misuse SportSpot: no fake bookings, no automated access or scraping, no attempts to break "
                "or bypass its security, and no use that breaks the law.",
            ),
        ),
        Section(
            "7. Liability",
            (
                "We provide SportSpot as it is and work to keep it available and accurate, but we are not liable "
                "for the venues' services or for indirect losses, to the extent the law allows. Nothing here limits "
                "your rights as a consumer.",
            ),
        ),
        Section(
            "8. Suspension",
            ("We may suspend or close accounts that break these terms. You can stop using SportSpot at any time.",),
        ),
        Section("9. Changes", ("If we change these terms we will tell you in the app before the changes apply.",)),
        Section(
            "10. Law and contact",
            (
                "Greek law applies, without affecting the consumer protection rules of the country where you live. "
                "Questions: [contact email].",
            ),
        ),
    ),
)

_TERMS_EL = LegalDocument(
    title="Όροι Χρήσης",
    draft_notice="Προσχέδιο: οι όροι δεν είναι ακόμη τελικοί.",
    updated_label="Τελευταία ενημέρωση",
    intro=(
        "Οι όροι αυτοί ισχύουν όταν χρησιμοποιείς την εφαρμογή και τον ιστότοπο SportSpot («SportSpot»), "
        "που λειτουργεί η [Επωνυμία εταιρείας], [διεύθυνση] («εμείς»). Δημιουργώντας λογαριασμό τους αποδέχεσαι."
    ),
    sections=(
        Section(
            "1. Τι κάνει το SportSpot",
            (
                "Το SportSpot επιτρέπει στους παίκτες να βρίσκουν αθλητικούς χώρους, να κλείνουν και να πληρώνουν "
                "γήπεδα, και στους χώρους να δημοσιεύουν τα γήπεδα, τα ωράρια και τις τιμές τους. Στην εφαρμογή "
                "μπορείς επίσης να οργανώνεις και να παρακολουθείς πρωταθλήματα.",
                "Το γήπεδο το παρέχει ο χώρος και όχι το SportSpot· ο χώρος είναι υπεύθυνος για αυτό, για τις τιμές, "
                "τα ωράρια, τους κανόνες και την πολιτική ακύρωσής του.",
            ),
        ),
        Section(
            "2. Ο λογαριασμός σου",
            (
                "Πρέπει να είσαι τουλάχιστον 16 ετών, να δίνεις σωστά στοιχεία και να προστατεύεις τους τρόπους "
                "σύνδεσής σου. Είσαι υπεύθυνος για ό,τι γίνεται στον λογαριασμό σου.",
                "Μπορείς να διαγράψεις τον λογαριασμό σου οποιαδήποτε στιγμή από Προφίλ > Διαγραφή λογαριασμού.",
            ),
        ),
        Section(
            "3. Κρατήσεις και πληρωμές",
            (
                "Η κράτηση είναι σύμβαση ανάμεσα σε εσένα και τον χώρο. Η τιμή, ο τρόπος πληρωμής και το περιθώριο "
                "ακύρωσης εμφανίζονται πριν την επιβεβαίωση.",
                "Οι πληρωμές με κάρτα γίνονται μέσω Stripe· δεν βλέπουμε ποτέ τα πλήρη στοιχεία της κάρτας σου. "
                "Οι επιστροφές ακολουθούν την πολιτική ακύρωσης του χώρου.",
                "Αν δεν εμφανιστείς, ο χώρος μπορεί να αρνηθεί μελλοντικές κρατήσεις ή να σε χρεώσει όπως ορίζει η πολιτική του.",
            ),
        ),
        Section(
            "4. Χώροι",
            (
                "Οι ιδιοκτήτες χώρων πρέπει να έχουν το δικαίωμα να διαθέτουν τα γήπεδά τους, να κρατούν ακριβή τα "
                "στοιχεία, τη διαθεσιμότητα και τις τιμές, να τηρούν τις επιβεβαιωμένες κρατήσεις και να χειρίζονται "
                "εμπιστευτικά τα στοιχεία επικοινωνίας των πελατών.",
            ),
        ),
        Section(
            "5. Κριτικές και περιεχόμενο",
            (
                "Οι κριτικές πρέπει να είναι ειλικρινείς, για τη δική σου εμπειρία, χωρίς προσβολές, προσωπικά δεδομένα "
                "άλλων ή διαφήμιση. Μπορούμε να αφαιρούμε περιεχόμενο που παραβιάζει τους όρους ή τον νόμο.",
            ),
        ),
        Section(
            "6. Αποδεκτή χρήση",
            (
                "Μην κάνεις κατάχρηση του SportSpot: όχι ψεύτικες κρατήσεις, όχι αυτοματοποιημένη πρόσβαση ή συλλογή "
                "δεδομένων, όχι προσπάθειες παράκαμψης της ασφάλειας και όχι παράνομη χρήση.",
            ),
        ),
        Section(
            "7. Ευθύνη",
            (
                "Παρέχουμε το SportSpot ως έχει και φροντίζουμε να είναι διαθέσιμο και ακριβές, αλλά δεν ευθυνόμαστε "
                "για τις υπηρεσίες των χώρων ή για έμμεσες ζημίες, στον βαθμό που επιτρέπει ο νόμος. Τίποτα εδώ δεν "
                "περιορίζει τα δικαιώματά σου ως καταναλωτή.",
            ),
        ),
        Section(
            "8. Αναστολή",
            (
                "Μπορούμε να αναστείλουμε ή να κλείσουμε λογαριασμούς που παραβιάζουν τους όρους. Μπορείς να σταματήσεις "
                "να χρησιμοποιείς το SportSpot οποιαδήποτε στιγμή.",
            ),
        ),
        Section("9. Αλλαγές", ("Αν αλλάξουμε τους όρους, θα σε ενημερώσουμε στην εφαρμογή πριν ισχύσουν οι αλλαγές.",)),
        Section(
            "10. Δίκαιο και επικοινωνία",
            (
                "Εφαρμόζεται το ελληνικό δίκαιο, με την επιφύλαξη των κανόνων προστασίας καταναλωτή της χώρας σου. "
                "Ερωτήσεις: [email επικοινωνίας].",
            ),
        ),
    ),
)

_PRIVACY_EN = LegalDocument(
    title="Privacy Policy",
    draft_notice="Draft: this policy is not final yet.",
    updated_label="Last updated",
    intro=(
        "[Company legal name], [address], is the controller of the personal data processed through SportSpot. "
        "This policy explains what we collect, why, and your rights under the GDPR."
    ),
    sections=(
        Section(
            "What we collect",
            (
                "Account: name, email, phone (optional for players), password (stored only as a secure hash) or the "
                "Google or Facebook account you sign in with (we receive your name, email and an account id, never "
                "your password).",
                "Bookings, payments (handled by Stripe; we keep the amount and status, not card numbers), reviews, "
                'favourites and league data you enter. Approximate location only when you use "near me", and it is '
                "not stored.",
                "Security data: signed-in devices, sign-in times and IP-based rate limits.",
            ),
        ),
        Section(
            "Personalised recommendations",
            (
                'The "Recommended" order in Explore is based on your own activity: the sports you book and follow, '
                "venues you book, favourite, rate and open, and the days, times and prices you usually book. For "
                "this we keep a count of the venue pages you open, deleted after 180 days. Your activity is used only "
                "for your own list. You can turn personalisation off in your profile at any time; this also deletes "
                "the venue pages counted so far, and you then see the same general order as everyone else.",
            ),
        ),
        Section(
            "Why",
            (
                "To provide the service and your bookings (contract), to keep accounts secure and prevent abuse "
                "(legitimate interest), to send required emails such as codes and security notices, and to meet "
                "legal obligations such as accounting.",
            ),
        ),
        Section(
            "Who sees it",
            (
                "The venue you book sees your name, phone and email for that booking. Other users see your name on "
                "reviews and leagues. Service providers process data on our behalf: hosting, email delivery, Stripe, "
                "and Google or Facebook if you sign in with them. We do not sell personal data.",
            ),
        ),
        Section(
            "How long",
            (
                "As long as your account exists. When you delete it, your personal data is removed or anonymised, "
                "except what the law requires us to keep (for example payment records).",
            ),
        ),
        Section(
            "Your rights",
            (
                "You can access, correct, export or delete your data, object to or restrict processing, and complain "
                "to the Hellenic Data Protection Authority (www.dpa.gr). Contact: [privacy email].",
            ),
        ),
    ),
)

_PRIVACY_EL = LegalDocument(
    title="Πολιτική Απορρήτου",
    draft_notice="Προσχέδιο: η πολιτική δεν είναι ακόμη τελική.",
    updated_label="Τελευταία ενημέρωση",
    intro=(
        "Υπεύθυνος επεξεργασίας των προσωπικών δεδομένων στο SportSpot είναι η [Επωνυμία εταιρείας], [διεύθυνση]. "
        "Η πολιτική εξηγεί τι συλλέγουμε, γιατί και ποια δικαιώματα έχεις σύμφωνα με τον ΓΚΠΔ."
    ),
    sections=(
        Section(
            "Τι συλλέγουμε",
            (
                "Λογαριασμός: όνομα, email, τηλέφωνο (προαιρετικό για παίκτες), κωδικός (μόνο ως ασφαλές hash) ή ο "
                "λογαριασμός Google ή Facebook με τον οποίο συνδέεσαι (λαμβάνουμε όνομα, email και αναγνωριστικό, "
                "ποτέ τον κωδικό σου).",
                "Κρατήσεις, πληρωμές (μέσω Stripe· κρατάμε ποσό και κατάσταση, όχι αριθμούς καρτών), κριτικές, "
                "αγαπημένα και δεδομένα πρωταθλημάτων. Κατά προσέγγιση τοποθεσία μόνο όταν χρησιμοποιείς το «Κοντά μου», "
                "χωρίς να αποθηκεύεται.",
                "Δεδομένα ασφαλείας: συνδεδεμένες συσκευές, ώρες σύνδεσης και όρια αιτημάτων ανά IP.",
            ),
        ),
        Section(
            "Εξατομικευμένες προτάσεις",
            (
                "Η σειρά «Προτεινόμενα» στην Εξερεύνηση βασίζεται στη δική σου δραστηριότητα: τα αθλήματα που "
                "κλείνεις και ακολουθείς, τους χώρους που κλείνεις, βάζεις στα αγαπημένα, βαθμολογείς και ανοίγεις, "
                "και τις μέρες, ώρες και τιμές που συνήθως επιλέγεις. Γι' αυτό κρατάμε πόσες φορές άνοιξες τη σελίδα "
                "κάθε χώρου, για 180 ημέρες. Η δραστηριότητά σου χρησιμοποιείται μόνο για τη δική σου λίστα. Μπορείς "
                "να απενεργοποιήσεις την εξατομίκευση από το προφίλ σου οποιαδήποτε στιγμή· τότε διαγράφονται και οι "
                "προβολές που έχουν καταγραφεί και βλέπεις την ίδια γενική σειρά με όλους.",
            ),
        ),
        Section(
            "Γιατί",
            (
                "Για να παρέχουμε την υπηρεσία και τις κρατήσεις σου (σύμβαση), για την ασφάλεια των λογαριασμών και "
                "την αποτροπή καταχρήσεων (έννομο συμφέρον), για τα απαραίτητα email όπως κωδικούς και ειδοποιήσεις "
                "ασφαλείας, και για νομικές υποχρεώσεις όπως η λογιστική.",
            ),
        ),
        Section(
            "Ποιος τα βλέπει",
            (
                "Ο χώρος που κλείνεις βλέπει όνομα, τηλέφωνο και email για τη συγκεκριμένη κράτηση. Οι άλλοι χρήστες "
                "βλέπουν το όνομά σου σε κριτικές και πρωταθλήματα. Πάροχοι επεξεργάζονται δεδομένα για λογαριασμό μας: "
                "φιλοξενία, αποστολή email, Stripe, και Google ή Facebook αν συνδέεσαι με αυτά. Δεν πουλάμε προσωπικά δεδομένα.",
            ),
        ),
        Section(
            "Για πόσο",
            (
                "Όσο υπάρχει ο λογαριασμός σου. Όταν τον διαγράψεις, τα προσωπικά σου δεδομένα διαγράφονται ή "
                "ανωνυμοποιούνται, εκτός από όσα απαιτεί ο νόμος να κρατήσουμε (π.χ. στοιχεία πληρωμών).",
            ),
        ),
        Section(
            "Τα δικαιώματά σου",
            (
                "Μπορείς να ζητήσεις πρόσβαση, διόρθωση, φορητότητα ή διαγραφή, να αντιταχθείς ή να περιορίσεις την "
                "επεξεργασία και να υποβάλεις καταγγελία στην Αρχή Προστασίας Δεδομένων (www.dpa.gr). "
                "Επικοινωνία: [email απορρήτου].",
            ),
        ),
    ),
)

DOCUMENTS: dict[tuple[DocumentKind, str], LegalDocument] = {
    ("terms", "en"): _TERMS_EN,
    ("terms", "el"): _TERMS_EL,
    ("privacy", "en"): _PRIVACY_EN,
    ("privacy", "el"): _PRIVACY_EL,
}
