"""Build the two-split result figure directly from the audited comparison table."""
import csv
from io import StringIO
from xml.sax.saxutils import escape


def figure(table):
    rows={(r["model"],r["ticket"]):r for r in csv.DictReader(StringIO(table))}
    glm,deep="glm-4.7-flashx","deepseek-flash"
    out=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1060 595" width="1060" height="595">',
         '<title>ComputeHub-Ops · 五轮逐题结果</title>',
         '<rect width="1060" height="595" rx="16" fill="#f5f8fb"/>',
         '<g font-family="Segoe UI, PingFang SC, Microsoft YaHei, Noto Sans CJK SC, sans-serif" fill="#193249">']
    def text(x,y,s,size=16,weight=500,anchor="start",color="#193249"):
        out.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}" fill="{color}">{escape(str(s))}</text>')
    def box(x,y,w,h,color):
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{color}" rx="5"/>')
    def mark(x,y,success):
        box(x-20,y-12,40,24,"#057965" if success else "#fee3d7")
        path="M-7 0L-2 5L7 -5" if success else "M-5 -5L5 5M5 -5L-5 5"
        color="#fff" if success else "#ae401d"
        out.append(f'<path transform="translate({x} {y})" d="{path}" fill="none" stroke="{color}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>')
    text(32,43,"逐题验收结果",26,700)
    text(212,42,"ComputeHub-Ops   /   GLM-4.7-FlashX   +   DeepSeek Flash",15,500,color="#567089")
    mark(868,34,True)
    text(895,40,"通过",14)
    mark(955,34,False)
    text(982,40,"失败",14)
    box(22,68,637,504,"#fff")
    box(677,68,361,504,"#fff")
    text(43,108,"回归集  ·  8 题",21,700)
    text(698,108,"独立测试集  ·  12 题",21,700)
    text(43,137,"每列对应实际运行轮次，DeepSeek 未参加第 2、3 轮。",15,400,color="#567089")
    text(698,137,"仅在第 5 轮评测。",15,400,color="#567089")
    text(342,179,"GLM",17,700,"middle")
    text(563,179,"DeepSeek",17,700,"middle")
    left = [(glm,k,238+52*(k-1)) for k in range(1,6)]+[(deep,k,511+52*i) for i,k in enumerate((1,4,5))]
    right = [(glm,5,861),(deep,5,961)]
    for _,k,x in left:
        text(x,207,k,15,600,"middle","#567089")
    text(861,171,"GLM",16,700,"middle")
    text(961,171,"DeepSeek",16,700,"middle")
    names=["重复投递","写入回滚","消费积压","正常确认","观测缺失","预热偏差","正常在途","采样过期"]
    reserved=["等待 30 秒","重复投递","预热多 7 份","采样 11 秒","等待 31 秒","回滚后入队",
              "补偿缺失","多条在途","其他单排队","预热与去重","低库存积压","多租户回滚"]
    for p,n,start,step,cols,x0 in [("R",8,234,36,left,43),("H",12,197,28,right,698)]:
        for i in range(n):
            k=f"{p}{i+1:02d}"
            y=start+i*step
            text(x0,y+5,k,15,600,color="#47647d")
            if p=="R":
                text(x0+50,y+5,names[i],15)
            else:
                text(x0+42,y+5,reserved[i],14,400,color="#47647d")
        text(x0,552,"通过数",16,700)
        for m,r,x in cols:
            total=0
            for i in range(n):
                code=f"{p}{i+1:02d}"
                verdict=rows[m,code][f"r{r}_verdict"]
                if not verdict:
                    raise ValueError("Missing measured result")
                mark(x,start+step*i,verdict=="ok")
                total+=int(verdict=="ok")
            text(x,552,f"{total}/{n}",16,700,"middle")
    out.extend(["</g>","</svg>",""])
    return "\n".join(out)
