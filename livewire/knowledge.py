"""Built-in knowledge base for the local brain.

Each topic has: ``id``, ``title``, ``keywords`` (single words or phrases),
``answer`` (first reply) and ``more`` (what "tell me more" returns).
Answers are short and spoken-friendly: sentences end cleanly so the
sentence chunker can hand them to text-to-speech one at a time.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Topic:
    id: str
    title: str
    keywords: tuple[str, ...]
    answer: str
    more: str


def _t(id: str, title: str, keywords: str, answer: str, more: str) -> Topic:
    return Topic(id, title, tuple(k.strip() for k in keywords.split(",") if k.strip()), answer, more)


TOPICS: tuple[Topic, ...] = (
    # --- LIVEWIRE itself -------------------------------------------------
    _t(
        "livewire", "how LIVEWIRE works",
        "livewire, this app, this demo, how do you work, how does this work, architecture",
        "LIVEWIRE is a real-time voice loop. Your browser turns speech into text, a WebSocket carries it "
        "here, a brain streams a reply token by token, and the browser speaks each sentence as soon as it "
        "is complete.",
        "Every stage is timestamped. The server measures time to first token and streaming rate on its "
        "own clock, the browser measures recognition and time to first audio on its clock, and the "
        "waterfall shows both without ever mixing the two clocks.",
    ),
    _t(
        "barge_in", "barge-in",
        "barge in, barge-in, interrupt, interruption, talk over, cut you off, stop talking",
        "Barge-in means you can talk over me. The moment you speak or press talk while I am replying, "
        "the browser cancels speech, the server cancels the reply stream, and I go back to listening.",
        "Cancellation happens on both sides. The browser stops audio locally without waiting for the "
        "network, then tells the server, which cancels the generation task so no stale tokens arrive "
        "afterwards.",
    ),
    _t(
        "latency", "latency",
        "latency, lag, delay, how fast, slow, speed of reply, milliseconds",
        "Latency is the delay between finishing your sentence and hearing my first word. For a "
        "conversation to feel natural that gap should stay under about a second, which is why LIVEWIRE "
        "streams every stage instead of waiting for whole results.",
        "The biggest wins come from overlap. Recognition streams partial text, the brain streams tokens, "
        "and speech starts on the first complete sentence, so the stages run in parallel rather than end "
        "to end.",
    ),
    _t(
        "waterfall", "the latency waterfall",
        "waterfall, latency hud, hud, timeline, stage timings, chart",
        "The waterfall draws one bar per stage of the last turn on a shared millisecond axis. Zero is the "
        "moment you stopped talking, and the dashed line is the first-audio budget.",
        "Bars come from measured marks only. If a stage did not happen, for example speech recognition "
        "on a typed turn, it is simply absent rather than drawn as a guess.",
    ),
    _t(
        "ttft", "time to first token",
        "ttft, time to first token, first token",
        "Time to first token is how long the brain takes to produce the first piece of its reply. It "
        "dominates perceived latency, because nothing can be shown or spoken before it.",
        "LIVEWIRE measures it twice: on the server, from receiving your text to emitting the first token, "
        "and in the browser, from sending to receiving it. The difference is transport overhead.",
    ),
    _t(
        "percentiles", "p50 and p95",
        "p50, p95, percentile, percentiles, median, tail latency",
        "The p50 is the median turn, and the p95 is the turn that is slower than ninety five percent of "
        "the others. Users remember the slow tail, so p95 matters more than the average.",
        "Percentiles here use linear interpolation between ranked samples, the same definition numpy uses "
        "by default, and they are recomputed after every turn from the measured values.",
    ),
    _t(
        "degradation", "graceful degradation",
        "degradation, degrade, fallback, graceful, ladder, failure, fail",
        "Graceful degradation means the conversation survives failures. No microphone means typed input, "
        "no speech engine means text replies, a failing model means the local brain takes over, and a "
        "dropped socket reconnects and resumes.",
        "Each rung is a designed decision rather than an accident. The badges at the top always show "
        "which modalities are live, and a notice explains every downgrade when it happens.",
    ),
    _t(
        "websocket", "WebSockets",
        "websocket, websockets, socket, full duplex",
        "A WebSocket is a single long-lived connection where both sides can send messages at any time. "
        "That full duplex channel is what lets tokens stream to you while your barge-in travels the "
        "other way.",
        "It starts as an ordinary HTTP request that is upgraded, then carries small framed messages with "
        "very little overhead. LIVEWIRE numbers every server event so a reconnecting client can ask for "
        "exactly what it missed.",
    ),
    _t(
        "speech_recognition", "speech recognition",
        "speech recognition, asr, speech to text, transcription, transcribe, recognise, recognize",
        "Speech recognition turns audio into text. Here it uses the browser's Web Speech API, which "
        "reports partial guesses while you talk and a final transcript when you pause.",
        "In Chrome and Edge the audio is sent to the vendor's cloud recogniser, so it needs a network "
        "connection. When it is missing or fails, LIVEWIRE switches you to typed input automatically.",
    ),
    _t(
        "tts", "text to speech",
        "text to speech, tts, speech synthesis, synthesis, voice output, speak",
        "Text to speech turns my reply into audio. LIVEWIRE uses the browser's speech synthesis and feeds "
        "it one sentence at a time, so I start talking before the full reply exists.",
        "Sentence chunking is the trick. A sentence is a natural prosody unit, so speaking it early sounds "
        "right, while speaking individual tokens would sound broken.",
    ),
    _t(
        "vad", "voice activity detection",
        "voice activity detection, vad, silence detection, endpointing, end of speech",
        "Voice activity detection decides when someone is speaking. It is what lets a voice assistant "
        "notice that you started talking, and decide that you have finished.",
        "Endpointing is the hard part: wait too long and replies feel slow, cut too early and you get "
        "interrupted mid thought. Recognisers usually combine silence length with language cues.",
    ),
    _t(
        "echo_cancellation", "echo cancellation",
        "echo cancellation, echo, feedback, aec, headphones",
        "Echo cancellation removes the assistant's own voice from the microphone signal. Without it a "
        "voice assistant can hear itself and interrupt its own reply.",
        "Browsers apply it to captured audio, but synthesis played through speakers can still leak "
        "through. Headphones are the most reliable fix, and LIVEWIRE also ignores recognised speech that "
        "matches what it is currently saying.",
    ),
    _t(
        "streaming", "streaming",
        "streaming, stream, token streaming, server sent events, sse",
        "Streaming means sending results as they are produced instead of all at once. You see my first "
        "words in milliseconds rather than waiting for the whole answer.",
        "Language model APIs usually stream over server sent events, one small JSON chunk per token. "
        "LIVEWIRE reads that stream and forwards each token over the WebSocket the moment it arrives.",
    ),
    # --- AI / ML -----------------------------------------------------------
    _t(
        "llm", "large language models",
        "large language model, llm, language model, gpt, gemini, chatbot",
        "A large language model is a neural network trained to predict the next token of text. Repeating "
        "that prediction one token at a time produces whole answers.",
        "Their knowledge comes from training data, which is why they can be fluent yet wrong. Grounding "
        "them in retrieved documents and checking outputs are the usual defences.",
    ),
    _t(
        "tokens", "tokens",
        "token, tokens, tokenizer, tokenisation, tokenization",
        "A token is the unit a language model reads and writes, often a word or a piece of one. As a "
        "rough rule, one English word is about one and a third tokens.",
        "Pricing, context limits and speed are all measured in tokens. Tokens per second, shown in the "
        "HUD, is how fast a reply is being produced once it has started.",
    ),
    _t(
        "transformer", "transformers",
        "transformer, transformers, attention, self attention",
        "A transformer is the neural network design behind modern language models. Its key idea is "
        "attention, which lets every token weigh how relevant every other token is.",
        "Transformers process a whole sequence in parallel during training, which is why they scale so "
        "well on modern hardware. They were introduced in the 2017 paper Attention Is All You Need.",
    ),
    _t(
        "neural_network", "neural networks",
        "neural network, neural networks, deep learning, neurons, backpropagation",
        "A neural network is layers of simple units whose connection weights are learned from examples. "
        "Training nudges the weights to reduce the error on each example.",
        "The nudging uses backpropagation, which computes how much each weight contributed to the error, "
        "and gradient descent, which moves each weight a small step in the direction that reduces it.",
    ),
    _t(
        "embeddings", "embeddings",
        "embedding, embeddings, vector, vectors, semantic search",
        "An embedding is a list of numbers that represents meaning. Texts with similar meaning end up "
        "with nearby vectors, so you can search by meaning instead of exact words.",
        "Similarity is usually measured with the cosine of the angle between vectors. Vector databases "
        "index millions of embeddings so the nearest ones can be found quickly.",
    ),
    _t(
        "rag", "retrieval augmented generation",
        "rag, retrieval augmented generation, retrieval, grounding",
        "Retrieval augmented generation means looking up relevant documents first and giving them to the "
        "model with your question. The model then answers from those sources instead of from memory "
        "alone.",
        "It reduces made up answers and lets you update knowledge without retraining. Quality depends "
        "mostly on retrieval: if the right passage is not found, the model cannot use it.",
    ),
    _t(
        "hallucination", "hallucinations",
        "hallucination, hallucinations, hallucinate, make things up, made up",
        "A hallucination is when a model states something false with confidence. It happens because the "
        "model generates plausible text, not verified facts.",
        "That is why this local brain says I don't know when a question is outside its topics. An honest "
        "gap is better than a fluent invention.",
    ),
    # --- Computing ---------------------------------------------------------
    _t(
        "dns", "DNS",
        "dns, domain name system, domain name, name server",
        "DNS is the internet's phone book. It translates a name like example dot com into the numeric IP "
        "address that computers actually connect to.",
        "Your device asks a resolver, which walks from the root servers to the top level domain servers "
        "to the site's own name servers, and caches the answer for a time set by the record.",
    ),
    _t(
        "tcp_udp", "TCP versus UDP",
        "tcp, udp, transport protocol, packets",
        "TCP delivers a reliable, ordered stream and resends anything lost. UDP just sends packets with "
        "no guarantees, which makes it lighter and faster.",
        "Real-time media often prefers UDP, because a late audio packet is useless anyway. WebSockets run "
        "over TCP, which is fine for text events like the ones LIVEWIRE sends.",
    ),
    _t(
        "http", "HTTP",
        "http, https, web request, rest api, status code",
        "HTTP is the request and response protocol of the web. A client asks for a resource with a method "
        "like GET or POST, and the server replies with a status code and a body.",
        "HTTPS is HTTP inside an encrypted TLS connection. Status codes in the 200s mean success, the 400s "
        "mean a client mistake, and the 500s mean the server failed.",
    ),
    _t(
        "python", "Python",
        "python, programming language, asyncio",
        "Python is a readable, general purpose programming language. It is popular for data work, "
        "automation, web back ends and machine learning.",
        "This server is written in Python with FastAPI. Its asyncio event loop lets one process stream "
        "replies to many WebSockets at once without a thread per connection.",
    ),
    _t(
        "recursion", "recursion",
        "recursion, recursive, base case",
        "Recursion is when a function solves a problem by calling itself on a smaller version of it. "
        "Every recursive function needs a base case that stops the calls.",
        "Classic examples are walking a tree or computing a factorial. Any recursion can be rewritten as "
        "a loop with an explicit stack, which avoids running out of call depth.",
    ),
    _t(
        "big_o", "Big O notation",
        "big o, complexity, time complexity, algorithm speed, o of n",
        "Big O notation describes how an algorithm's cost grows with input size. Order n grows in step "
        "with the input, order n squared grows with its square.",
        "It ignores constants and focuses on the dominant term. Binary search is order log n, which is why "
        "it can search a billion sorted items in about thirty steps.",
    ),
    _t(
        "git", "Git",
        "git, version control, commit, branch, merge",
        "Git is a version control system. It records snapshots of your project as commits, so you can see "
        "history, branch off to experiment and merge work back together.",
        "Every clone holds the full history, which makes most operations local and fast. Branches are "
        "just movable pointers to commits, so creating one is nearly free.",
    ),
    _t(
        "docker", "containers",
        "docker, container, containers, image",
        "A container packages an application with everything it needs to run, isolated from the rest of "
        "the system. Docker is the most common tool for building and running them.",
        "Unlike a virtual machine, a container shares the host's kernel, so it starts in moments and uses "
        "little memory. An image is the read only template a container is started from.",
    ),
    # --- Science -----------------------------------------------------------
    _t(
        "sky_blue", "why the sky is blue",
        "sky blue, sky is blue, blue sky, rayleigh, sky",
        "The sky is blue because air molecules scatter short blue wavelengths of sunlight much more than "
        "long red ones. That scattered blue light reaches your eyes from every direction.",
        "The effect is called Rayleigh scattering and it grows with the inverse fourth power of "
        "wavelength. At sunset light crosses far more air, the blue is scattered away, and reds remain.",
    ),
    _t(
        "black_hole", "black holes",
        "black hole, black holes, event horizon",
        "A black hole is a region where gravity is so strong that nothing, not even light, can escape. "
        "Its boundary is called the event horizon.",
        "Stellar black holes form when very massive stars collapse. Supermassive ones, millions to "
        "billions of times the Sun's mass, sit at the centres of most large galaxies, including ours.",
    ),
    _t(
        "speed_of_light", "the speed of light",
        "speed of light, light speed, how fast is light",
        "Light travels at about 300 thousand kilometres per second in a vacuum. Nothing that carries "
        "information can go faster.",
        "Even at that speed, light from the Sun takes about eight minutes to reach Earth. Over a long "
        "fibre route the delay adds up, which is part of the network latency you feel.",
    ),
    _t(
        "photosynthesis", "photosynthesis",
        "photosynthesis, plants, chlorophyll",
        "Photosynthesis is how plants turn light into food. Using sunlight, they combine carbon dioxide "
        "and water into sugar and release oxygen.",
        "It happens in chloroplasts, where the pigment chlorophyll absorbs mostly red and blue light. The "
        "green light it reflects is why leaves look green.",
    ),
    _t(
        "dna", "DNA",
        "dna, genes, gene, genetic, genome",
        "DNA is the molecule that stores genetic instructions. Its sequence of four chemical letters "
        "encodes how to build the proteins that run a living cell.",
        "It is a double helix of two complementary strands, which is what lets a cell copy it: each "
        "strand serves as a template for a new partner.",
    ),
    _t(
        "gravity", "gravity",
        "gravity, gravitation, why do things fall",
        "Gravity is the attraction between masses. It keeps you on the ground, the Moon around the Earth "
        "and the Earth around the Sun.",
        "Einstein's general relativity describes it as mass curving space and time, and objects following "
        "the straightest paths through that curved space.",
    ),
    _t(
        "moon_phases", "phases of the Moon",
        "moon phase, moon phases, phases of the moon, full moon, new moon, moon",
        "The Moon's phases come from how much of its sunlit half we can see. It is always half lit by the "
        "Sun, but our viewing angle changes as it orbits us.",
        "A full cycle from new moon to new moon takes about twenty nine and a half days. Eclipses are "
        "rarer because the Moon's orbit is tilted relative to Earth's.",
    ),
    _t(
        "rainbow", "rainbows",
        "rainbow, rainbows",
        "A rainbow appears when sunlight is bent, reflected and split into colours inside raindrops. Each "
        "colour leaves the drops at a slightly different angle.",
        "You always see it opposite the Sun, centred on the point directly behind your head. A fainter "
        "second rainbow with reversed colours comes from a second reflection inside each drop.",
    ),
    _t(
        "vaccines", "vaccines",
        "vaccine, vaccines, immunity, immune system",
        "A vaccine trains your immune system to recognise a germ without causing the disease. If the real "
        "germ shows up later, your body can respond quickly.",
        "Vaccines work by presenting a harmless piece or version of the germ, so the immune system builds "
        "antibodies and memory cells against it.",
    ),
    _t(
        "climate", "climate change",
        "climate change, global warming, greenhouse, carbon dioxide, co2",
        "Climate change is the long term warming of the planet, driven mainly by greenhouse gases from "
        "burning fossil fuels. Those gases trap heat that would otherwise escape to space.",
        "Carbon dioxide levels are now far higher than at any point in human history. The effects include "
        "rising seas, heavier downpours and more frequent heat waves.",
    ),
    # --- Everyday ------------------------------------------------------------
    _t(
        "sleep", "sleep",
        "sleep, sleeping, tired, insomnia",
        "Most adults need seven to nine hours of sleep. During sleep the brain consolidates memories and "
        "the body carries out repair.",
        "Consistent timing helps as much as duration. Bright light in the morning and less screen light "
        "late at night both help keep your body clock on schedule.",
    ),
    _t(
        "compound_interest", "compound interest",
        "compound interest, interest, compounding, savings",
        "Compound interest is interest earned on previous interest. Over time it makes savings grow faster "
        "and faster, not in a straight line.",
        "A handy shortcut is the rule of seventy two. Divide seventy two by the yearly percentage rate to "
        "estimate how many years it takes to double your money.",
    ),
    _t(
        "inflation", "inflation",
        "inflation, prices rising, cost of living",
        "Inflation is the general rise in prices over time, which means each unit of money buys a little "
        "less. Central banks usually aim for about two percent a year.",
        "To slow inflation, central banks typically raise interest rates, which makes borrowing more "
        "expensive and cools spending.",
    ),
    _t(
        "pomodoro", "the Pomodoro technique",
        "pomodoro, focus, productivity, concentrate, procrastination",
        "The Pomodoro technique is a focus method: work for twenty five minutes, then take a five minute "
        "break. After four rounds, take a longer break.",
        "It works because a short, fixed block is easy to start and the timer makes interruptions visible. "
        "Many people adjust the lengths to suit the task.",
    ),
)

TOPIC_BY_ID = {t.id: t for t in TOPICS}
assert len(TOPIC_BY_ID) == len(TOPICS), "duplicate topic id"
