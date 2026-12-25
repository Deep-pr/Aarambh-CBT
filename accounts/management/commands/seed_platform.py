from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from accounts.models import StudentProfile, User
from examinations.models import Examination, ExaminationQuestion, ExaminationSection
from questions.models import Chapter, Question, QuestionOption, Subject, Topic


class Command(BaseCommand):
    help = 'Seed initial JEE Main & Advanced syllabus, sample approved questions, mock tests, and local dev users.'

    @transaction.atomic
    def handle(self, *args, **options):
        # 1. Users
        admin_user, created = User.objects.get_or_create(
            username='admin_jee',
            defaults={
                'email': 'admin@aarambhjee.local',
                'first_name': 'Examination',
                'last_name': 'Controller',
                'role': User.Role.ADMIN,
                'is_staff': True,
                'is_superuser': True,
                'is_email_verified': True,
                'email_verified_at': timezone.now(),
            },
        )
        if created:
            admin_user.set_password('Admin@JEE2026!')
            admin_user.save()

        student_user, s_created = User.objects.get_or_create(
            username='student_demo',
            defaults={
                'email': 'aarav.sharma@aarambhjee.local',
                'first_name': 'Aarav',
                'last_name': 'Sharma',
                'role': User.Role.STUDENT,
                'is_staff': False,
                'is_superuser': False,
                'is_email_verified': True,
                'email_verified_at': timezone.now(),
            },
        )
        if s_created:
            student_user.set_password('Student@JEE2026!')
            student_user.save()
        StudentProfile.objects.get_or_create(
            user=student_user,
            defaults={
                'target_exam': StudentProfile.TargetExam.BOTH,
                'target_year': 2027,
                'institution': 'National Model Senior Secondary School',
                'city': 'New Delhi',
                'state': 'Delhi',
            },
        )

        # 2. Subjects, Full NCERT Class 11 & 12 Chapters & High-Yield Topics (~90 Chapters)
        # Existing 20 foundational chapters are preserved verbatim via get_or_create.
        syllabus = [
            ('Physics', 'PHY', 1, 'BOTH', [
                ('Kinematics & Laws of Motion', '11', ['Projectile Motion', 'Relative Velocity', 'Friction & Circular Dynamics']),
                ('Electrostatics & Capacitance', '12', ['Gauss Law', 'Electric Potential', 'Dielectric Capacitors']),
                ('Current Electricity & Magnetism', '12', ['Kirchhoff Circuits', 'Biot-Savart Law', 'Electromagnetic Induction']),
                ('Optics & Modern Physics', '12', ['Young Double Slit', 'Photoelectric Effect', 'Bohr Atomic Model']),
                ('Units, Dimensions & Error Analysis', '11', ['Dimensional Formulae', 'Vernier Calipers & Screw Gauge', 'Propagation of Errors']),
                ('Work, Energy & Power', '11', ['Work-Energy Theorem', 'Conservative Forces', 'Vertical Circular Motion']),
                ('Center of Mass & Collisions', '11', ['Elastic & Inelastic Collisions', 'Impulse & Momentum', 'Rocket Propulsion']),
                ('Rotational Motion', '11', ['Moment of Inertia', 'Torque & Angular Momentum', 'Rolling Motion']),
                ('Gravitation', '11', ['Kepler Laws', 'Orbital & Escape Velocity', 'Gravitational Potential']),
                ('Mechanical Properties of Solids & Fluids', '11', ['Young Modulus', 'Bernoulli Theorem', 'Surface Tension & Viscosity']),
                ('Thermal Properties & Calorimetry', '11', ['Thermal Expansion', 'Conduction & Newton Cooling']),
                ('Thermodynamics & Kinetic Theory of Gases', '11', ['First Law Processes', 'Carnot Engine', 'Degrees of Freedom']),
                ('Oscillations & Simple Harmonic Motion', '11', ['Spring-Block Systems', 'Simple & Physical Pendulum', 'Damped Oscillations']),
                ('Waves & Sound', '11', ['Standing Waves on Strings', 'Organ Pipes', 'Doppler Effect']),
                ('Moving Charges & Magnetic Effects', '12', ['Cyclotron Motion', 'Force on Current Wire', 'Moving Coil Galvanometer']),
                ('Alternating Current & EM Waves', '12', ['LCR Series Resonance', 'Transformers & Power Factor', 'Maxwell Equations']),
                ('Ray Optics & Optical Instruments', '12', ['Lens Maker Formula', 'Prism Deviation', 'Microscope & Telescope']),
                ('Dual Nature, Atoms & Nuclei', '12', ['De Broglie Wavelength', 'Radioactive Decay Law', 'Binding Energy']),
                ('Semiconductors & Electronic Devices', '12', ['PN Junction & Zener Diode', 'Logic Gates']),
            ]),
            ('Chemistry', 'CHM', 2, 'BOTH', [
                ('Atomic Structure & Chemical Bonding', '11', ['Quantum Numbers', 'VSEPR & Hybridization', 'Molecular Orbital Theory']),
                ('Chemical Thermodynamics & Equilibrium', '11', ['Gibbs Free Energy', 'Le Chatelier Principle', 'Ionic Equilibrium']),
                ('Electrochemistry & Chemical Kinetics', '12', ['Nernst Equation', 'First Order Kinetics', 'Arrhenius Equation']),
                ('Organic Reaction Mechanisms', '12', ['SN1 & SN2 Reactions', 'Aldol Condensation', 'Aromatic Electrophilic Substitution']),
                ('Some Basic Concepts of Chemistry (Mole Concept)', '11', ['Stoichiometry & Limiting Reagent', 'Molarity & Molality', 'Equivalent Concept']),
                ('Classification of Elements & Periodicity', '11', ['Ionization Enthalpy', 'Electron Gain Enthalpy', 'Atomic Radii Trends']),
                ('Redox Reactions', '11', ['Oxidation Number Method', 'Disproportionation', 'Volumetric Titration']),
                ('GOC & Isomerism', '11', ['Inductive & Resonance Effects', 'Geometrical & Optical Isomerism', 'Hyperconjugation']),
                ('Hydrocarbons', '11', ['Free Radical Halogenation', 'Markovnikov Addition', 'Ozonolysis & Alkynes']),
                ('Solutions & Colligative Properties', '12', ['Raoult Law', 'Osmotic Pressure', 'Van t Hoff Factor']),
                ('p-Block Elements', '12', ['Group 15-18 Oxoacids', 'Interhalogen Compounds', 'Noble Gas Fluorides']),
                ('d & f-Block Elements', '12', ['Variable Oxidation States', 'KMnO4 & K2Cr2O7', 'Lanthanoid Contraction']),
                ('Coordination Compounds', '12', ['Crystal Field Splitting', 'Werner Theory & Isomerism', 'Organometallics']),
                ('Haloalkanes & Haloarenes', '12', ['E1 & E2 Elimination', 'Grignard Reagents', 'Aryl Halide Reactivity']),
                ('Alcohols, Phenols & Ethers', '12', ['Lucas Test & Dehydration', 'Kolbe & Reimer-Tiemann', 'Williamson Synthesis']),
                ('Aldehydes, Ketones & Carboxylic Acids', '12', ['Nucleophilic Addition', 'Cannizzaro Reaction', 'Acidity of Carboxylic Acids']),
                ('Amines & Diazonium Salts', '12', ['Gabriel Phthalimide', 'Carbylamine Test', 'Coupling Reactions']),
                ('Biomolecules & Purification', '12', ['Carbohydrates & Amino Acids', 'DNA & RNA', 'Chromatography & Qualitative Analysis']),
            ]),
            ('Mathematics', 'MAT', 3, 'JEE', [
                ('Quadratic Equations & Complex Numbers', '11', ['Location of Roots', 'De Moivre Theorem', 'Argand Plane']),
                ('Differential & Integral Calculus', '12', ['Limits & Continuity', 'Maxima & Minima', 'Definite Integration']),
                ('Coordinate Geometry & Conics', '11', ['Straight Lines & Circles', 'Parabola & Tangent', 'Ellipse & Hyperbola']),
                ('Vectors, 3D Geometry & Probability', '12', ['Scalar Triple Product', 'Shortest Distance in 3D', 'Bayes Theorem']),
                ('Sets, Relations & Functions', '11', ['Domain & Range', 'Injective & Surjective Maps', 'Equivalence Relations']),
                ('Trigonometric Functions & Equations', '11', ['Compound Angles', 'General Solutions', 'Inverse Trigonometry']),
                ('Sequences & Series', '11', ['AP, GP & HP', 'AM-GM Inequality', 'Method of Differences']),
                ('Permutations & Combinations', '11', ['Circular Permutations', 'Multinomial Theorem', 'Derangements']),
                ('Binomial Theorem', '11', ['General & Middle Term', 'Binomial Coefficients', 'Remainder Problems']),
                ('Matrices & Determinants', '12', ['Adjoint & Inverse', 'System of Linear Equations', 'Cayley-Hamilton Properties']),
                ('Continuity, Differentiability & AOD', '12', ['Rolle & LMVT', 'Tangents & Normals', 'Monotonicity']),
                ('Indefinite Integration & Differential Equations', '12', ['Integration by Parts', 'Linear & Homogeneous DE', 'Area Under Curves']),
                ('Statistics & Linear Programming', '11', ['Mean, Variance & SD', 'Combined Variance']),
            ]),
            ('Botany', 'BOT', 4, 'NEET', [
                ('Plant Kingdom & Morphology', '11', ['Algae & Bryophytes', 'Inflorescence & Placentation']),
                ('Cell Cycle & Plant Physiology', '11', ['Mitosis & Meiosis', 'Photosynthesis C3 & C4 Pathways']),
                ('Genetics & Molecular Inheritance', '12', ['Mendelian Crosses', 'Lac Operon & Transcription']),
                ('Biotechnology & Ecology', '12', ['Recombinant DNA Technology', 'Ecosystem Energy Flow']),
                ('Biological Classification', '11', ['Five Kingdom Classification', 'Fungi & Lichens', 'Viruses & Viroids']),
                ('Anatomy of Flowering Plants', '11', ['Vascular Bundles', 'Monocot vs Dicot Stem', 'Secondary Growth']),
                ('Cell: The Unit of Life', '11', ['Prokaryotic vs Eukaryotic Cell', 'Mitochondria & Chloroplast', 'Endomembrane System']),
                ('Respiration in Plants', '11', ['Glycolysis & Krebs Cycle', 'Electron Transport System', 'Respiratory Quotient']),
                ('Plant Growth & Regulators', '11', ['Auxin & Gibberellin', 'Ethylene & Abscisic Acid', 'Photoperiodism']),
                ('Sexual Reproduction in Flowering Plants', '12', ['Microsporogenesis', 'Double Fertilization', 'Apomixis & Polyembryony']),
                ('Microbes in Human Welfare', '12', ['Sewage Treatment', 'Biofertilizers & Biocontrol', 'Industrial Fermentation']),
                ('Organisms, Populations & Biodiversity', '12', ['Population Growth Curves', 'Species-Area Relationship', 'In-situ & Ex-situ Conservation']),
            ]),
            ('Zoology', 'ZOO', 5, 'NEET', [
                ('Animal Kingdom & Structural Organisation', '11', ['Chordates & Non-Chordates', 'Epithelial & Connective Tissues']),
                ('Human Digestion, Breathing & Circulation', '11', ['Cardiac Cycle & ECG', 'Oxygen Dissociation Curve']),
                ('Human Reproduction & Embryonic Development', '12', ['Gametogenesis', 'Hormonal Regulation']),
                ('Human Health, Immunity & Evolution', '12', ['Antibody Structure', 'Hardy-Weinberg Equilibrium']),
                ('Biomolecules in Living Systems', '11', ['Enzyme Kinetics', 'Proteins & Polysaccharides', 'Nucleic Acids']),
                ('Excretory Products & Elimination', '11', ['Nephron & Urine Formation', 'Counter-Current Mechanism', 'RAAS Regulation']),
                ('Locomotion & Movement', '11', ['Sarcomere & Sliding Filament', 'Types of Joints', 'Axial & Appendicular Skeleton']),
                ('Neural Control & Coordination', '11', ['Action Potential', 'Synaptic Transmission', 'Human Brain & Sensory Organs']),
                ('Chemical Coordination & Integration', '11', ['Pituitary & Thyroid Hormones', 'Adrenal & Pancreatic Hormones', 'Mechanism of Hormone Action']),
                ('Reproductive Health', '12', ['Contraceptive Methods', 'ART (IVF, ZIFT, GIFT)', 'STIs']),
                ('Biotechnology & its Applications', '12', ['Bt Cotton & Pest Resistance', 'Gene Therapy (ADA)', 'ELISA & Molecular Diagnosis']),
            ]),
        ]

        subjects_map = {}
        chapters_map = {}
        for sub_name, code, order, relevance, ch_list in syllabus:
            sub, _ = Subject.objects.get_or_create(
                code=code,
                defaults={'name': sub_name, 'display_order': order},
            )
            subjects_map[code] = sub
            for idx, (ch_name, cls_lvl, topics) in enumerate(ch_list, start=1):
                ch, _ = Chapter.objects.get_or_create(
                    subject=sub,
                    name=ch_name,
                    defaults={
                        'class_level': cls_lvl,
                        'exam_relevance': relevance,
                        'display_order': idx,
                    },
                )
                chapters_map[ch_name] = ch
                for tp_name in topics:
                    Topic.objects.get_or_create(chapter=ch, name=tp_name)

        # 3. Sample JEE Practice Questions (Approved)
        sample_questions = [
            {
                'exam_type': Question.ExamType.JEE_MAIN,
                'subject': subjects_map['PHY'],
                'chapter': chapters_map['Kinematics & Laws of Motion'],
                'question_type': Question.QuestionType.SINGLE_MCQ,
                'difficulty': Question.Difficulty.MODERATE,
                'statement': 'A projectile is launched from horizontal ground with speed $u = 20\\text{ m/s}$ at an angle $\\theta = 60^\\circ$ to the horizontal. Taking $g = 10\\text{ m/s}^2$, find the radius of curvature of its trajectory at the highest point.',
                'options': [('A', '$10\\text{ m}$'), ('B', '$20\\text{ m}$'), ('C', '$40\\text{ m}$'), ('D', '$5\\text{ m}$')],
                'correct_answer': {'option': 'A'},
                'explanation': 'At the highest point, speed is $v = u\\cos 60^\\circ = 10\\text{ m/s}$ and normal acceleration is $g = 10\\text{ m/s}^2$. Hence $R = v^2/g = 100/10 = 10\\text{ m}$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_MAIN,
                'subject': subjects_map['PHY'],
                'chapter': chapters_map['Electrostatics & Capacitance'],
                'question_type': Question.QuestionType.NUMERICAL,
                'difficulty': Question.Difficulty.MODERATE,
                'statement': 'A parallel-plate capacitor of capacitance $C = 4\\,\\mu\\text{F}$ is charged to $50\\text{ V}$ and then disconnected from the battery. If a dielectric slab of constant $K = 2$ completely fills the gap, calculate the new stored electrostatic energy in $\\text{mJ}$.',
                'options': [],
                'correct_answer': {'value': 2.5, 'tolerance': 0.05},
                'explanation': 'Initial energy $U_i = \\frac{1}{2}CV^2 = 5\\text{ mJ}$. With constant charge $Q$, $U_f = U_i/K = 2.5\\text{ mJ}$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_ADVANCED,
                'subject': subjects_map['PHY'],
                'chapter': chapters_map['Optics & Modern Physics'],
                'question_type': Question.QuestionType.MULTI_MCQ,
                'difficulty': Question.Difficulty.DIFFICULT,
                'statement': 'In a photoelectric effect experiment with a metal of work function $\\phi = 2.0\\text{ eV}$, monochromatic light of photon energy $5.0\\text{ eV}$ is incident on the cathode. Which of the following statements is/are correct?',
                'options': [
                    ('A', 'Maximum kinetic energy of emitted photoelectrons is $3.0\\text{ eV}$.'),
                    ('B', 'Stopping potential is $3.0\\text{ V}$.'),
                    ('C', 'Increasing intensity doubles the stopping potential.'),
                    ('D', 'Threshold wavelength corresponds to $2.0\\text{ eV}$ photon energy.'),
                ],
                'correct_answer': {'options': ['A', 'B', 'D']},
                'explanation': '$K_{\\max} = h\\nu - \\phi = 3.0\\text{ eV}$, so stopping potential is $3.0\\text{ V}$ (independent of intensity).',
                'pos': Decimal('4.00'),
                'neg': Decimal('2.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_MAIN,
                'subject': subjects_map['CHM'],
                'chapter': chapters_map['Chemical Thermodynamics & Equilibrium'],
                'question_type': Question.QuestionType.SINGLE_MCQ,
                'difficulty': Question.Difficulty.EASY,
                'statement': 'For a reaction with $\\Delta H = -40\\text{ kJ mol}^{-1}$ and $\\Delta S = -100\\text{ J K}^{-1}\\text{ mol}^{-1}$, above what temperature does the reaction become non-spontaneous?',
                'options': [('A', '$250\\text{ K}$'), ('B', '$300\\text{ K}$'), ('C', '$400\\text{ K}$'), ('D', '$500\\text{ K}$')],
                'correct_answer': {'option': 'C'},
                'explanation': '$\\Delta G = \\Delta H - T\\Delta S = 0 \\implies T = \\frac{40000}{100} = 400\\text{ K}$. Above $400\\text{ K}$, $\\Delta G > 0$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_MAIN,
                'subject': subjects_map['CHM'],
                'chapter': chapters_map['Electrochemistry & Chemical Kinetics'],
                'question_type': Question.QuestionType.INTEGER,
                'difficulty': Question.Difficulty.MODERATE,
                'statement': 'A first-order reaction is $75\\%$ complete in $60\\text{ minutes}$. Find the half-life of the reaction in minutes.',
                'options': [],
                'correct_answer': {'value': 30},
                'explanation': '$75\\%$ completion requires $2t_{1/2}$, so $t_{1/2} = 60/2 = 30\\text{ minutes}$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_ADVANCED,
                'subject': subjects_map['CHM'],
                'chapter': chapters_map['Atomic Structure & Chemical Bonding'],
                'question_type': Question.QuestionType.ASSERTION_REASON,
                'difficulty': Question.Difficulty.MODERATE,
                'statement': '**Statement-1 (Assertion):** The dipole moment of $\\text{NH}_3$ is greater than that of $\\text{NF}_3$.\n**Statement-2 (Reason):** In $\\text{NH}_3$, the orbital dipole due to the lone pair reinforces the resultant $\\text{N}-\\text{H}$ bond dipoles, whereas in $\\text{NF}_3$ it opposes the $\\text{N}-\\text{F}$ bond dipoles.',
                'options': [
                    ('A', 'Both Statement-1 and Statement-2 are true, and Statement-2 is the correct explanation of Statement-1.'),
                    ('B', 'Both Statement-1 and Statement-2 are true, but Statement-2 is NOT the correct explanation of Statement-1.'),
                    ('C', 'Statement-1 is true, but Statement-2 is false.'),
                    ('D', 'Statement-1 is false, but Statement-2 is true.'),
                ],
                'correct_answer': {'option': 'A'},
                'explanation': 'Vector addition of lone-pair and bond moments confirms $\\mu(\\text{NH}_3) > \\mu(\\text{NF}_3)$.',
                'pos': Decimal('3.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_MAIN,
                'subject': subjects_map['MAT'],
                'chapter': chapters_map['Differential & Integral Calculus'],
                'question_type': Question.QuestionType.SINGLE_MCQ,
                'difficulty': Question.Difficulty.MODERATE,
                'statement': 'Evaluate the definite integral $I = \\int_0^{\\pi/2} \\frac{\\sin^3 x}{\\sin^3 x + \\cos^3 x}\\,dx$.',
                'options': [('A', '$\\frac{\\pi}{2}$'), ('B', '$\\frac{\\pi}{4}$'), ('C', '$\\frac{\\pi}{6}$'), ('D', '$\\frac{\\pi}{8}$')],
                'correct_answer': {'option': 'B'},
                'explanation': 'Using King property $f(x) \\to f(\\pi/2 - x)$, $2I = \\int_0^{\\pi/2} 1\\,dx = \\frac{\\pi}{2} \\implies I = \\frac{\\pi}{4}$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_MAIN,
                'subject': subjects_map['MAT'],
                'chapter': chapters_map['Quadratic Equations & Complex Numbers'],
                'question_type': Question.QuestionType.INTEGER,
                'difficulty': Question.Difficulty.EASY,
                'statement': 'If $\\alpha$ and $\\beta$ are roots of $x^2 - 5x + 6 = 0$, find the value of $\\alpha^2 + \\beta^2$.',
                'options': [],
                'correct_answer': {'value': 13},
                'explanation': '$\\alpha^2 + \\beta^2 = (\\alpha + \\beta)^2 - 2\\alpha\\beta = 25 - 12 = 13$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
            {
                'exam_type': Question.ExamType.JEE_ADVANCED,
                'subject': subjects_map['MAT'],
                'chapter': chapters_map['Coordinate Geometry & Conics'],
                'question_type': Question.QuestionType.COMPREHENSION,
                'difficulty': Question.Difficulty.DIFFICULT,
                'comprehension_passage': 'Consider the parabola $y^2 = 8x$ with focus $S(2, 0)$. A focal chord $PQ$ is drawn through $S$ making an angle of $60^\\circ$ with the positive x-axis.',
                'statement': 'Find the length of the focal chord $PQ$.',
                'options': [('A', '$\\frac{32}{3}$'), ('B', '$\\frac{16}{3}$'), ('C', '$8$'), ('D', '$16$')],
                'correct_answer': {'option': 'A'},
                'explanation': 'Length of focal chord of $y^2 = 4ax$ inclined at angle $\\theta$ is $4a\\csc^2\\theta = 8 \\cdot (4/3) = 32/3$.',
                'pos': Decimal('4.00'),
                'neg': Decimal('1.00'),
            },
        ]

        created_qs = {}
        for idx, item in enumerate(sample_questions, start=1):
            c_hash = Question.compute_content_hash(item['statement'], item.get('comprehension_passage', ''))
            q, q_new = Question.objects.get_or_create(
                content_hash=c_hash,
                defaults={
                    'exam_type': item['exam_type'],
                    'subject': item['subject'],
                    'chapter': item['chapter'],
                    'question_type': item['question_type'],
                    'difficulty': item['difficulty'],
                    'comprehension_passage': item.get('comprehension_passage', ''),
                    'statement': item['statement'],
                    'correct_answer': item['correct_answer'],
                    'explanation': item['explanation'],
                    'positive_marks': item['pos'],
                    'negative_marks': item['neg'],
                    'source': Question.Source.MANUAL,
                    'approval_status': Question.ApprovalStatus.APPROVED,
                    'created_by': admin_user,
                    'approved_by': admin_user,
                    'approved_at': timezone.now(),
                },
            )
            if q_new and item['options']:
                corr_set = (
                    set(item['correct_answer'].get('options', []))
                    if item['question_type'] == Question.QuestionType.MULTI_MCQ
                    else {item['correct_answer'].get('option')}
                )
                for o_idx, (lbl, txt) in enumerate(item['options'], start=1):
                    QuestionOption.objects.create(
                        question=q,
                        label=lbl,
                        text=txt,
                        is_correct=(lbl in corr_set),
                        display_order=o_idx,
                    )
            created_qs[idx] = q

        # 4. Sample Published Examinations
        def ensure_exam(code, title, exam_type, category, duration, subject=None, chapter=None, q_specs=None):
            exam, ex_created = Examination.objects.get_or_create(
                code=code,
                defaults={
                    'title': title,
                    'exam_type': exam_type,
                    'test_category': category,
                    'subject': subject,
                    'chapter': chapter,
                    'duration_minutes': duration,
                    'description': f'Original {title} following official JEE examination pattern.',
                    'status': Examination.Status.PUBLISHED,
                    'show_solutions_to_students': True,
                    'is_active': True,
                    'created_by': admin_user,
                },
            )
            if ex_created and q_specs:
                q_num = 1
                for order, (sec_name, sub_obj, partial, q_list) in enumerate(q_specs, start=1):
                    sec = ExaminationSection.objects.create(
                        examination=exam,
                        name=sec_name,
                        subject=sub_obj,
                        display_order=order,
                        positive_marks=Decimal('4.00'),
                        negative_marks=Decimal('1.00'),
                        partial_marking=partial,
                    )
                    for q_obj in q_list:
                        ExaminationQuestion.objects.create(
                            examination=exam,
                            section=sec,
                            question=q_obj,
                            question_number=q_num,
                            positive_marks=q_obj.positive_marks,
                            negative_marks=q_obj.negative_marks,
                            partial_marking=partial,
                        )
                        q_num += 1
                exam.recalculate_totals()

        ensure_exam(
            code='JEEM-MOCK-01',
            title='JEE Main Full-Length Mock Test #1',
            exam_type=Examination.ExamType.JEE_MAIN,
            category=Examination.TestCategory.FULL_LENGTH,
            duration=180,
            q_specs=[
                ('Physics - Section A & B', subjects_map['PHY'], False, [created_qs[1], created_qs[2]]),
                ('Chemistry - Section A & B', subjects_map['CHM'], False, [created_qs[4], created_qs[5]]),
                ('Mathematics - Section A & B', subjects_map['MAT'], False, [created_qs[7], created_qs[8]]),
            ],
        )

        ensure_exam(
            code='JEEA-MOCK-01',
            title='JEE Advanced Paper-1 Simulation',
            exam_type=Examination.ExamType.JEE_ADVANCED,
            category=Examination.TestCategory.FULL_LENGTH,
            duration=180,
            q_specs=[
                ('Physics (Advanced)', subjects_map['PHY'], True, [created_qs[3]]),
                ('Chemistry (Advanced)', subjects_map['CHM'], False, [created_qs[6]]),
                ('Mathematics (Advanced)', subjects_map['MAT'], False, [created_qs[9]]),
            ],
        )

        ensure_exam(
            code='PHY-SUB-01',
            title='Physics Subject-Wise Assessment',
            exam_type=Examination.ExamType.JEE_MAIN,
            category=Examination.TestCategory.SUBJECT_WISE,
            duration=60,
            subject=subjects_map['PHY'],
            q_specs=[
                ('Physics Core', subjects_map['PHY'], True, [created_qs[1], created_qs[2], created_qs[3]]),
            ],
        )

        ensure_exam(
            code='KIN-CHP-01',
            title='Kinematics & Laws of Motion Drill',
            exam_type=Examination.ExamType.JEE_MAIN,
            category=Examination.TestCategory.CHAPTER_WISE,
            duration=30,
            subject=subjects_map['PHY'],
            chapter=chapters_map['Kinematics & Laws of Motion'],
            q_specs=[
                ('Kinematics Drill', subjects_map['PHY'], False, [created_qs[1]]),
            ],
        )

        self.stdout.write(self.style.SUCCESS('Seeded JEE Mock Platform successfully!'))
        self.stdout.write('  Admin login   : admin_jee / Admin@JEE2026!')
        self.stdout.write('  Student login : student_demo / Student@JEE2026!')
