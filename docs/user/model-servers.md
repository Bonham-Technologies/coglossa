# Connect your model servers

Coglossa does not ship a translation model. It uses the model servers you already run: any
server that speaks the OpenAI-compatible API, such as vLLM, Ollama, TGI, the llama.cpp server or
LM Studio. Coglossa sends its requests to those servers and nowhere else.

You set them up in `config/coglossa.yaml`, which `install.sh` creates from the example. It has
three parts that matter: your servers, their models, and which model does each job.

## Your servers (backends)

```yaml
backends:
  gpu-a:
    base_url: http://<server>:8000/v1
    max_concurrency: 4
    timeout_s: 120
```

- `base_url` is the server's address, ending in `/v1`.
- `max_concurrency` is the most requests Coglossa sends to the server at once.
- `timeout_s` is the most time one request may take, from sending it to the last word of the
  answer. A request that takes longer is stopped and tried again.

For a server on the same computer as Coglossa, use `http://host.docker.internal:<port>/v1`.
Ollama listens only on 127.0.0.1 by default, which Coglossa's containers cannot reach: start it
with `OLLAMA_HOST=0.0.0.0`.

## Their models

```yaml
models:
  main-model:
    backend: gpu-a
    name: Qwen/Qwen3-72B-Instruct
    context_window: 32768
    structured_output: json_schema
```

- The first line is a name you choose; the jobs below refer to the model by it.
- `backend` is the server it runs on.
- `name` is the model's id exactly as the server lists it. Find it with
  `curl http://<server>:<port>/v1/models`.
- `context_window` is how much text the model takes in at once, in tokens.
- `structured_output` is `json_schema`, `json_object` or `none`, whichever the server supports.

## Which model does each job (roles)

```yaml
roles:
  literal_translator:    { model: main-model }
  contextual_translator: { model: main-model }
  reviewer:              { model: main-model }
  profiler_guide:        { model: main-model }
  judge:                 { model: second-model }
  roundtrip:             { model: second-model }
```

- Two translators render every passage, one close to the words and one for the meaning in
  context. A model from a second family catches more.
- The reviewer settles their differences, and the guide builder (`profiler_guide`) writes the
  translation guide: the names, terms and style the translation follows.
- The judge, which scores errors, and the back-translator (`roundtrip`) are optional, but give
  them a model from a different family than the translators and the reviewer. A model that
  checks its own work shares its blind spots, so its scores flatter. Without a judge there is
  no style score, and passages keep a lower reliability tier.
- An optional `ocr` role names a vision model that reads scanned pages and pictures of text,
  and the text in pictures inside Word, PowerPoint and PDF files. Without it, scans and
  pictures of text are refused, and Word, PowerPoint and PDF files with text are read exactly
  as before, their pictures passed over.
- An optional `transcribe` role names a speech-to-text model, such as Whisper served by vLLM,
  that hears recordings of speech so they can be translated as subtitles. Its server must answer
  the OpenAI Transcriptions API, `POST /v1/audio/transcriptions`. The model still needs a
  `context_window` (at least 2048), though a speech model doesn't use it. See
  [Translating recordings of speech](../operator-guide.md#translating-recordings-of-speech) in
  the operator guide.
- Optional routes give some language pairs other models, for example a dedicated translation
  model that covers only some languages. See
  [Other models for some languages](../operator-guide.md#other-models-for-some-languages-routes) in the
  operator guide.

## API keys

If a server needs a key, put it in `.env`, never in the settings file:

```
GPU_A_KEY=the-key
```

and name the variable in the backend:

```yaml
backends:
  gpu-a:
    api_key_env: GPU_A_KEY
```

## Models that think before they answer

Some models think before they answer, which costs many more tokens and time and can cut the
answer short. Most servers let you turn thinking off with an option in the request: put it under
`extra_body` in the model's entry, and Coglossa adds it to every request to that model. For
vLLM serving Qwen3:

```yaml
models:
  main-model:
    extra_body:
      chat_template_kwargs: { enable_thinking: false }
```

The operator guide's [Model server options](../operator-guide.md#model-server-options) section
has more, including what Coglossa does when a model repeats itself.

## Apply the change and check it

The services read the settings only when they start. After any change:

```sh
docker compose up -d --wait --force-recreate migrate api worker
docker compose exec api coglossa doctor
```

`doctor` checks each server and model: that the server answers, that the model id is one it
lists, and that it supports the structured output you set. When a check fails, it says how to
fix it.
