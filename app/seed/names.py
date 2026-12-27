"""Deterministic name/address/identifier generation for demo data.

No Faker or other new dependency — a handful of Indian-flavoured name pools
plus the stdlib `random.Random(seed)` gives a dataset that reads like a real
college roster and reproduces identically across runs of `seed-demo --reset`.
"""

import itertools
from collections.abc import Iterator
from random import Random

FIRST_NAMES_MALE = (
    "Aarav", "Vihaan", "Arjun", "Sai", "Reyansh", "Krishna", "Ishaan", "Rohan",
    "Aditya", "Vivaan", "Kabir", "Dhruv", "Karthik", "Manoj", "Suresh", "Ganesh",
    "Praveen", "Naveen", "Vikram", "Rahul", "Ajay", "Sanjay", "Deepak", "Kiran",
    "Ramesh", "Anand", "Bharath", "Chandra", "Dinesh", "Elango", "Farhan", "Gokul",
    "Hari", "Imran", "Jagan", "Kumar", "Lokesh", "Madhavan", "Nithin", "Om",
    "Pranav", "Rajesh", "Sathish", "Tarun", "Uday", "Varun", "Yash", "Zubin",
    "Abinesh", "Balaji",
)

FIRST_NAMES_FEMALE = (
    "Ananya", "Diya", "Ira", "Kavya", "Myra", "Saanvi", "Aadhya", "Anika",
    "Divya", "Lakshmi", "Meena", "Nisha", "Pooja", "Radha", "Sangeetha", "Uma",
    "Vidya", "Yamini", "Zara", "Asha", "Bhavana", "Chitra", "Deepa", "Esha",
    "Fathima", "Gayathri", "Hema", "Indira", "Jyothi", "Kalpana", "Latha",
    "Malini", "Nandini", "Padma", "Rani", "Shalini", "Swathi", "Tara", "Usha",
    "Vani", "Aishwarya", "Bhagya", "Charulatha", "Devika", "Geetha", "Harini",
    "Janani", "Kavitha", "Lavanya", "Mahima",
)

LAST_NAMES = (
    "Sharma", "Verma", "Iyer", "Nair", "Menon", "Pillai", "Reddy", "Rao",
    "Gupta", "Singh", "Kumar", "Krishnan", "Subramaniam", "Raman", "Murthy",
    "Chowdhury", "Bose", "Das", "Ghosh", "Mukherjee", "Naidu", "Chandran",
    "Venkatesan", "Balasubramanian", "Ramanathan", "Srinivasan", "Natarajan",
    "Shetty", "Kamath", "Prabhu", "Hegde", "Bhat", "Achar", "Gowda", "Patil",
    "Deshmukh", "Joshi", "Kulkarni", "Pandey", "Mishra", "Tiwari", "Yadav",
    "Chauhan", "Thakur", "Agarwal", "Bansal", "Jain", "Mehta", "Shah", "Trivedi",
)

STREETS = (
    "Anna Salai", "Gandhi Road", "Nehru Street", "Mount Road", "College Road",
    "Temple Street", "Market Street", "Station Road", "Lake View Road",
    "Church Street", "Bazaar Street", "Park Avenue", "Hill Road", "River Street",
    "Canal Bank Road", "North Main Road", "South Main Road", "East Coast Road",
)

CITIES = (
    ("Chennai", "Tamil Nadu"), ("Coimbatore", "Tamil Nadu"), ("Madurai", "Tamil Nadu"),
    ("Trichy", "Tamil Nadu"), ("Salem", "Tamil Nadu"), ("Bengaluru", "Karnataka"),
    ("Mysuru", "Karnataka"), ("Hyderabad", "Telangana"), ("Vijayawada", "Andhra Pradesh"),
    ("Kochi", "Kerala"), ("Thiruvananthapuram", "Kerala"), ("Mumbai", "Maharashtra"),
    ("Pune", "Maharashtra"), ("Nagpur", "Maharashtra"), ("Delhi", "Delhi"),
    ("Jaipur", "Rajasthan"), ("Lucknow", "Uttar Pradesh"), ("Kolkata", "West Bengal"),
    ("Bhubaneswar", "Odisha"), ("Guwahati", "Assam"),
)

REASONS_DROPOUT = (
    "Family relocated out of state",
    "Financial difficulty at home",
    "Health reasons",
    "Took up employment",
    "Personal reasons",
    "Shifted to another institution",
)

REASONS_CANCEL = (
    "Never reported for classes",
    "Joined another college instead",
    "Withdrew before joining",
)

REASONS_READMIT = (
    "Family situation resolved — rejoining the programme",
    "Cleared outstanding dues and requested re-admission",
    "Returned after resolving personal circumstances",
)

MISC_LABELS = (
    ("ID Card Reissue", 150),
    ("Late Fee Fine", 200),
    ("Duplicate Marksheet", 300),
    ("Library Fine", 100),
    ("Bonafide Certificate", 100),
    ("Hostel Damage Fine", 500),
)


def full_name(rng: Random) -> tuple[str, str]:
    """Returns (name, gender) — gender drives both the name pool and the
    student's `gender` field, since names double as their own signal here."""
    gender = rng.choice(("male", "female"))
    first = rng.choice(FIRST_NAMES_MALE if gender == "male" else FIRST_NAMES_FEMALE)
    last = rng.choice(LAST_NAMES)
    return f"{first} {last}", gender


def guardian_name(rng: Random, student_last_name: str) -> str:
    first = rng.choice(FIRST_NAMES_MALE)
    return f"Mr. {first} {student_last_name}"


def address(rng: Random) -> str:
    house_no = rng.randint(1, 250)
    street = rng.choice(STREETS)
    city, state = rng.choice(CITIES)
    pincode = rng.randint(500000, 699999)
    return f"{house_no}, {street}, {city}, {state} - {pincode}"


def phone(rng: Random) -> str:
    return f"{rng.choice(('9', '8', '7', '6'))}{rng.randint(0, 999_999_999):09d}"


def teacher_name(rng: Random) -> str:
    gender = rng.choice(("male", "female"))
    first = rng.choice(FIRST_NAMES_MALE if gender == "male" else FIRST_NAMES_FEMALE)
    last = rng.choice(LAST_NAMES)
    title = rng.choice(("Dr.", "Prof.", "Mr.", "Ms."))
    return f"{title} {first} {last}"


def aadhaar_sequence(start: int = 900_000_000_001) -> Iterator[str]:
    """12-digit Aadhaar numbers, sequential so uniqueness is trivial to satisfy
    across all 5,000 students without a collision check."""
    return (f"{n:012d}" for n in itertools.count(start))


def misc_charge(rng: Random) -> tuple[str, int]:
    return rng.choice(MISC_LABELS)
