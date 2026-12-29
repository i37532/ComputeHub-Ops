"""Frozen local model, no tools or API, diagnose from fully collected held-out evidence.
Each case is presented under every cyclic rotation of the six labels."""
import argparse
import json
import sys
from pathlib import Path

import torch
from transformers import AutoTokenizer, AutoModelForCausalLM

BASE = Path(__file__).resolve().parents[1]
LABELS = {
    "CONFIRMED":"订单已入库",
    "IN_FLIGHT":"消息等待在30秒内",
    "DELIVERY_DELAY":"消息积压超过30秒",
    "PERSIST_FAILED":"写数据库失败需补偿",
    "WARMUP_DRIFT":"预热库存填错",
    "UNKNOWN":"数据不足无法判断"
}

def prompt(row, choices):
    d, c, w, s = (row.get(k, {}) for k in ("delivery","compensation","warmup","stock"))
    yes = lambda x: {True:"是",False:"否",None:"未知"}[x]
    return ("根据这笔订单的记录选择最合适的结论。采样超过10秒视为失效。"
            f"数据库查到订单：{yes(row['order']['http']==200)}，"
            f"缓存库存{s['redisStock']}，数据库库存{s['dbAvailableStock']}，"
            f"预热时写入{w['loaded']}，当时数据库库存{w['dbAtLoad']}，"
            f"已消费：{yes(d.get('acked'))}，排队消息{d.get('pending','未知')}，"
            f"等待{d.get('ageSec','未知')}秒，采样距今{d.get('sampleAgeSec','未知')}秒，"
            f"有待落库补偿：{yes(c.get('pendingForOrder'))}。\n"
            +"\n".join(f"{ch}. {LABELS[k]}" for ch,k in zip("ABCDEF", choices))+
            "\n请只回答一个大写字母。")

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--weights",type=Path,default=BASE.parent/"Myminimind"/"minimind-3")
    ap.add_argument("--data",type=Path,default=BASE/"data")
    ap.add_argument("--output",type=Path,default=BASE/"runs"/"local-probe.json")
    args=ap.parse_args()
    torch.set_num_threads(3)
    tok=AutoTokenizer.from_pretrained(str(args.weights),local_files_only=True)
    model=AutoModelForCausalLM.from_pretrained(str(args.weights),local_files_only=True,
                                               dtype=torch.float32).eval()
    ids=[tok.encode(c,add_special_tokens=False) for c in "ABCDEF"]
    assert all(len(c)==1 for c in ids)
    data=json.loads((args.data/"observations.json").read_text(encoding="utf-8"))
    truth=json.loads((args.data/"truth.json").read_text(encoding="utf-8"))
    trials=[]
    for row in data:
        key=row["id"]
        if truth[key]["split"]!="holdout":
            continue
        opts=list(LABELS)
        guesses=[]
        for _ in opts:
            text=tok.apply_chat_template([{"role":"user","content":prompt(row,opts)}],
                                         tokenize=False,add_generation_prompt=True)
            tokens=tok(text,return_tensors="pt",add_special_tokens=False)["input_ids"]
            with torch.inference_mode():
                logits=model(tokens,use_cache=False).logits[0,-1,[v[0] for v in ids]]
            pick=int(logits.argmax())
            guesses.append(dict(letter="ABCDEF"[pick], predicted=opts[pick]))
            opts=opts[1:]+opts[:1]
        trials.append(dict(id=key,expected=truth[key]["expected"],predictions=guesses))
    stats=dict(model=args.weights.name,parameters=model.num_parameters(),cases=len(trials),
               runs=sum(len(t["predictions"]) for t in trials),
               correct=sum(p["predicted"]==t["expected"] for t in trials for p in t["predictions"]),
               stable=sum(len(set(p["predicted"] for p in t["predictions"]))==1 for t in trials))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps({"stats":stats,"trials":trials},indent=2),encoding="utf8")
    print(stats)

if __name__=="__main__":
    main()
