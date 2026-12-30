import sys,time; sys.path.insert(0,"."); sys.stdout.reconfigure(encoding="utf-8")
import knowledge as kb, pricing
def e(d,n,p,o=None,st=None,bud=None,m=None,stops=None):
    b=kb.estimate_budget(kb.get_destination(d),n,p,st,bud,m,o,stops)
    print("%s %dN %dng từ %s T%s -> %s tổng %s [%s-%s] | %s %.1fh | %s | %s%s" % ("+".join("%s(%d)"%(x["name"],x["days"]) for x in b["route"]),n,p,b["origin_name"],m,b["style_vi"],f'{b["total_vnd"]:,}',f'{b["range_vnd"][0]:,}',f'{b["range_vnd"][1]:,}',b["transport"]["label"],b["transport"]["hours"],
      {k:f"{v/1e6:.2f}" for k,v in b["breakdown_vnd"].items()},{k:f"{v/1e6:.1f}" for k,v in b["all_styles_vnd"].items()}, (" fit "+str(b.get("fit_days")) if b.get("fit_days") else "")+(" NOTE "+b["style_note"] if b.get("style_note") else "")))
e("da_lat",3,2,None,None,5000000,12); e("da_lat",3,2,"ho_chi_minh",None,5000000,12); e("da_lat",3,1,"ho_chi_minh",None,None,7)
e("phu_quoc",4,2,None,None,None,6); e("phu_quoc",4,2,"ho_chi_minh"); e("sa_pa",2,2); e("sa_pa",3,4,None,"luxury"); e("ha_giang",4,2,None,"backpacker",None,10)
e("vung_tau",2,2,"ho_chi_minh"); e("can_tho",2,2,"ho_chi_minh"); e("ninh_binh",1,2); e("ninh_binh",2,2,None,"budget"); e("ta_xua",3,2,None,"luxury"); e("con_dao",3,2,"ho_chi_minh")
e("ly_son",3,2); e("co_to",3,2); e("nam_du",3,2,"can_tho"); e("hue",10,2,None,None,None,4); e("ha_giang",14,2,None,None,None,10); e("da_nang",6,2,None,None,None,4,["da_nang","hoi_an","hue"]); e("phu_quoc",12,2); e("hai_phong",1,2); e("ha_noi",3,2); e("ca_mau",7,3,"ho_chi_minh")
e("hoi_an",5,2,None,None,3000000,4)
print()
for kw in [dict(month=1,climate="warm"),dict(month=12,budget_vnd=3000000,days=3),dict(month=12,days=2),dict(month=1,days=3,origin="can_tho",tags=["biển"],budget_vnd=2500000),dict(month=9,region="Tây Bắc",tags=["ruộng bậc thang"]),dict(month=7,region="Miền Tây"),dict(month=6,tags=["biển"],days=4,people=4,budget_vnd=20000000),dict(month=1,days=1)]:
    t=time.time(); r=kb.recommend(**kw); print(kw,"%.2fs"%(time.time()-t))
    for x in r: print("   %-24s %-14s %dN rẻ nhất %s | %s %s | %s %.1fh | %s%s"%(x["name"],x["province"],x["days"],f'{x["min_cost_vnd"]:,}',x["style_vi"],f'{x["cost_vnd"]:,}',x["transport"],x["transport_hours"],x["reason"][:70]," OVER" if x["over_budget"] else ""))
t=time.time(); R=kb.all_provinces(12); print(len(R),"%.2fs"%(time.time()-t))
for r in R: print("%-16s %-26s %s %s - %s %s"%(r["province"],r["destination"],r["days"],f'{r["low_vnd"]:,}',f'{r["high_vnd"]:,}',r["others"]))
